"""A single FFmpeg video pass with bounded memory, even with hundreds of cuts."""

from __future__ import annotations

import os
import tempfile
from contextlib import closing
from fractions import Fraction
from pathlib import Path

from lecturecut.media import decode_pcm, probe, run_ffmpeg, sha256
from lecturecut.editing.semantic import retained_words
from lecturecut.subtitles.subtitle_builder import WordTiming, cues_to_srt, cues_to_vtt, group_words_into_cues
from lecturecut.editing.timeline import Keep, timeline_segments, remap_words

RATE = 48000
STAGED_SRT = "edited.srt"


def selection(keeps: list[Keep]) -> str:
    """Balanced tree avoids a deep filter expression and O(cuts) work per frame."""
    if len(keeps) == 1:
        k = keeps[0]
        inside = f"between(n,{k.start},{k.end - 1})"
        if k.compressed:
            # Exactly length frames, evenly distributed from the first source frame.
            return f"({inside}*lt(mod((n-{k.start})*{k.length},{k.end-k.start}),{k.length}))"
        return inside
    mid = len(keeps) // 2
    return (f"if(lt(n,{keeps[mid].start}),"
            f"{selection(keeps[:mid])},{selection(keeps[mid:])})")


def joined_audio(pcm: Path, channels: int, fps: Fraction, keeps: list[Keep]):
    """Trim decoded audio in samples with a 4 ms fade at edit boundaries.

    Round *cumulative* output boundaries, never individual clip durations.
    This keeps fractional video rates within half an audio sample of the edit.
    """
    import numpy as np

    def samples(frame: int) -> int:
        return round(frame * RATE / fps)

    stride = 4 * channels
    with pcm.open("rb") as f:
        for k in keeps:
            f.seek(samples(k.start) * stride)
            length = samples(k.output + k.length) - samples(k.output)
            fade = min(round(.004 * RATE), length // 2)
            # Leave at least a fade's worth of audio for the last block.
            pos = 0
            while pos < length:
                count = min(int(2 * RATE / k.rate), length - pos)
                if 0 < length - pos - count < fade:
                    count = length - pos
                if k.compressed:
                    # Average each source sample range, keeping memory bounded even for long gaps.
                    size = samples(k.end) - samples(k.start)
                    edges = np.arange(pos, pos + count + 1, dtype=np.int64) * size // length
                    width = (edges[-1] - edges[0]) * stride
                    raw = f.read(width).ljust(width, b"\0")
                    audio = np.frombuffer(raw, dtype="<f4").reshape(-1, channels)
                    reduced = np.add.reduceat(audio, edges[:-1] - edges[0], axis=0)
                    reduced /= np.diff(edges)[:, None]
                    block = reduced.tobytes()
                else:
                    block = f.read(count * stride).ljust(count * stride, b"\0")
                if fade and (pos == 0 or pos + count == length):
                    audio = np.frombuffer(block, dtype="<f4").reshape(-1, channels).copy()
                    ramp = np.linspace(0, 1, fade, dtype=np.float32)[:, None]
                    if not pos and k.start:
                        audio[:fade] *= ramp
                    if pos + count == length:
                        audio[-fade:] *= ramp[::-1]
                    block = audio.tobytes()
                yield block
                pos += count


def render_video(source: Path, info: dict, keeps: list[Keep], target: Path,
                 *, preset: str = "veryfast", crf: int = 19, progress=None, prepared_pcm=None,
                 embed_subtitles: bool = False, burn_subtitles: bool = False) -> None:
    """Render to a caller-owned staging directory. Never overwrite the source."""
    fps = Fraction(info["fps"])
    frames = info["frames"]
    channels = info["channels"]
    pcm = prepared_pcm or target.parent / "source.f32"
    def decoded(us):
        if progress:
            elapsed = us / 1e6
            progress(2 + min(8, int(8 * elapsed * fps / frames)), "Preparing audio")

    if prepared_pcm is None:
        decoded(0)
        decode_pcm(source, info["audio_stream"], RATE, channels, pcm, on_update=decoded)
    if not pcm.stat().st_size:
        raise ValueError("No audio to render.")
    # Normalize VFR to the project frame grid and keep the original A/V offset.
    # Reading the graph from disk also avoids the Windows command line limit.
    graph = target.parent / "video.ffgraph"
    filters = (
        f"[0:{info['video_stream']}]fps={fps}:start_time=0,"
        f"tpad=stop_mode=clone:stop={frames},trim=end_frame={keeps[-1].end},"
        f"select='{selection(keeps)}',setpts=N,pad=ceil(iw/2)*2:ceil(ih/2)*2"
    )
    if burn_subtitles:
        # Draw on the edited clock, after removing frames and retiming pauses.
        # Only the child process changes directory, keeping paths out of the filter syntax.
        filters += (f",subtitles=filename={STAGED_SRT}:force_style="
                    "'FontName=Arial,FontSize=17,Outline=1.25,Shadow=0,MarginV=12,Alignment=2'")
    graph.write_text(filters + "[v]", encoding="ascii")
    args = ["-i", str(source.resolve()), "-f", "f32le", "-ar", str(RATE), "-ac", str(channels), "-i", "pipe:0"]
    if embed_subtitles:
        # Use the staged, retimed SRT. The source may have its own unedited tracks.
        args += ["-f", "srt", "-i", STAGED_SRT]
    args += ["-/filter_complex", graph.name, "-map", "[v]", "-map", "1:a:0"]
    if embed_subtitles:
        args += ["-map", "2:s:0", "-c:s", "mov_text", "-disposition:s:0", "0" if burn_subtitles else "default",
                 "-metadata:s:s:0", "handler_name=LectureCut subtitles"]
    args += [
        "-map_chapters", "-1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-preset", preset, "-crf", str(crf), "-fps_mode", "cfr",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", target.name,
    ]
    total = sum(k.length for k in keeps)
    last_percent = 0

    def encoded(frame):
        nonlocal last_percent
        if progress:
            progress(10 + min(87, 87 * frame // total), f"Encoding video   ·   {frame:,} / {total:,} frames")
        else:
            percent = 10 * (10 * frame // total)
            if percent > last_percent:
                print(f"  {percent}%", flush=True)
                last_percent = percent

    if not progress:
        print(f"Encoding {total:,} frames at {fps} fps...", flush=True)
    encoded(0)
    # A broken pipe leaves the generator suspended inside its PCM file context.
    # Close it explicitly before Windows removes the staging directory.
    with closing(joined_audio(pcm, channels, fps, keeps)) as blocks:
        try:
            run_ffmpeg(args, blocks=blocks, metric="frame", on_update=encoded, cwd=target.parent)
        except RuntimeError as exc:
            if burn_subtitles and "No such filter" in str(exc) and "subtitles" in str(exc):
                raise RuntimeError("Burning subtitles requires FFmpeg with the subtitles filter (libass).") from exc
            raise
    if progress:
        progress(98, "Checking video and audio timing")
    streams = probe(target)["streams"]
    if embed_subtitles and not any(s.get("codec_name") == "mov_text" for s in streams):
        raise RuntimeError("The exported MP4 is missing its subtitle track.")
    video = next(s for s in streams if s["codec_type"] == "video")
    audio = next(s for s in streams if s["codec_type"] == "audio")
    expected = float(total / fps)
    if (int(video["nb_frames"]) != total or abs(float(video["duration"]) - expected) > .001
            or abs(float(audio["duration"]) - expected) > .025):
        raise RuntimeError("Rendered frame count or stream duration disagrees with timeline.")


def export_paths(target: Path, subtitles_only=False):
    extensions = (".srt", ".vtt") if subtitles_only else (".mp4", ".srt", ".vtt")
    return [target.with_suffix(ext) for ext in extensions]


def _file_state(path: Path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def export_timeline(path: Path, data: dict, target: Path, *, subtitles_only=False,
                    embed_subtitles=False, burn_subtitles=False, preset="veryfast", crf=19, subtitle_settings=None,
                    progress=None, prepared_pcm=None):
    """Render a caller-owned timeline snapshot, including unsaved desktop changes."""
    if subtitles_only and (embed_subtitles or burn_subtitles):
        raise ValueError("Embedding or burning subtitles requires an MP4 export.")
    info = data["source"]
    source = (path.parent / info["path"]).resolve()
    outputs = export_paths(target, subtitles_only)
    if any(out.resolve() in (source, path.resolve()) or out.is_dir() for out in outputs):
        raise ValueError("Choose an output name that does not overwrite the source or timeline.")
    previous = {out: _file_state(out) for out in outputs}
    if progress:
        progress(0, "Checking original video")
    if not subtitles_only and sha256(source) != info["sha256"]:
        raise ValueError("Video does not match the timeline's source checksum.")
    if progress:
        progress(1, "Synchronizing subtitles")
    fps = Fraction(info["fps"])
    keeps = timeline_segments(data)
    duration = float(sum(k.length for k in keeps) / fps)
    words = remap_words([WordTiming(**w) for w in retained_words(data)], keeps, fps)
    cues = group_words_into_cues(words, media_duration=duration, **(subtitle_settings or {}))
    if (embed_subtitles or burn_subtitles) and not cues:
        raise ValueError("The edit has no subtitles. Turn off both subtitle options or restore some speech.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp)
        (stage / STAGED_SRT).write_text(cues_to_srt(cues), encoding="utf-8")
        (stage / "edited.vtt").write_text(cues_to_vtt(cues), encoding="utf-8")
        if not subtitles_only:
            render_video(source, info, keeps, stage / "edited.mp4", preset=preset, crf=crf,
                         progress=progress, prepared_pcm=prepared_pcm,
                         embed_subtitles=embed_subtitles, burn_subtitles=burn_subtitles)
        if progress:
            progress(99, "Finalizing files")
        for out in outputs:
            if _file_state(out) != previous[out]:
                raise ValueError(f"{out.name} changed during export. Choose a different output name.")
        # If any of the three destinations is locked, preserve the previous export.
        backups = {}
        written = []
        try:
            for out in outputs:
                if out.exists():
                    backup = stage / ("previous" + out.suffix)
                    os.replace(out, backup)
                    backups[out] = backup
            for out in outputs:
                os.replace(stage / ("edited" + out.suffix), out)
                written.append(out)
        except OSError:
            for out in written:
                out.unlink(missing_ok=True)
            for out, backup in backups.items():
                os.replace(backup, out)
            raise
    return len(words), len(cues)

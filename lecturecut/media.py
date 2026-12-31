"""Local media inspection, sample-aligned decoding and cached Silero analysis."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import tempfile
import threading
from fractions import Fraction
from pathlib import Path

from lecturecut.gemini.gemini_keys import media_environment

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save_json(path: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_text(text + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def probe(path: Path) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        check=True, stdout=subprocess.PIPE, creationflags=NO_WINDOW, env=media_environment(),
    )
    return json.loads(result.stdout)


def video_info(path: Path, *, allow_audio=False, allow_silent=False) -> dict:
    info = probe(path)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"
                  and not s["disposition"].get("attached_pic")), None)
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    if allow_silent and not video:
        raise ValueError("Slide matching needs a video stream.")
    if (not audio and not allow_silent) or (not video and not allow_audio):
        raise ValueError("Editing needs a video with an audio stream.")
    fmt = info["format"]
    if not video:
        duration = float(fmt.get("duration", audio.get("duration", 0)))
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Invalid audio duration.")
        # A virtual clock lets audio projects share the player's time mapping.
        return dict(sha256=sha256(path), fps="100", frames=math.ceil(duration * 100),
                    video_stream=None, audio_stream=audio["index"], channels=min(2, audio["channels"]))
    # FFmpeg subtracts the container start time unless -copyts is used.
    origin = float(fmt.get("start_time", 0))
    ends = [float(s.get("start_time", origin)) - origin + float(s["duration"])
            for s in (video, audio) if s and "duration" in s]
    duration = max(ends) if len(ends) == (2 if audio else 1) else float(fmt["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid media duration.")
    for field in ("r_frame_rate", "avg_frame_rate"):
        try:
            fps = Fraction(video.get(field, "0")).limit_denominator(1001)
        except (ValueError, ZeroDivisionError):
            continue
        if 1 <= fps <= 240:
            break
    else:
        raise ValueError("Could not determine a usable frame rate.")
    return dict(sha256=sha256(path), fps=str(fps), frames=math.ceil(round(duration * fps, 6)),
                video_stream=video["index"], audio_stream=audio["index"] if audio else None,
                channels=min(2, audio["channels"]) if audio else 0)


def run_ffmpeg(args, *, blocks=None, metric="out_time_us", on_update=None, cwd=None):
    """Read FFmpeg's progress stream while optionally feeding joined audio on stdin."""
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
               "-nostats", "-progress", "pipe:1", *args]
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
            command, cwd=cwd, stdin=subprocess.PIPE if blocks is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=errors, creationflags=NO_WINDOW, env=media_environment()) as proc:
        failures = []

        def feed():
            try:
                with proc.stdin:
                    for block in blocks:
                        proc.stdin.write(block)
            except Exception as exc:
                failures.append(exc)

        writer = threading.Thread(target=feed) if blocks is not None else None
        if writer:
            writer.start()
        try:
            for line in proc.stdout:
                key, _, value = line.strip().partition(b"=")
                if on_update and key == metric.encode() and value.isdigit():
                    on_update(int(value))
            proc.wait()
        finally:
            # A cancelled export must release the pipes before staging is cleaned up.
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if writer:
                writer.join()
        if proc.returncode:
            errors.seek(0)
            detail = errors.read().decode("utf-8", "replace").strip()
            raise RuntimeError(detail[-1200:] or f"FFmpeg failed (exit {proc.returncode}).")
        if failures:
            raise failures[0]


def decode_pcm(source: Path, stream: int, rate: int, channels: int, target: Path, *, on_update=None) -> None:
    """Keep the original clock including any leading audio delay."""
    run_ffmpeg([
        "-i", str(source),
        "-map", f"0:{stream}", "-af", f"aresample={rate}:async=1:first_pts=0",
        "-ac", str(channels), "-f", "f32le", str(target),
    ], on_update=on_update)


def speech_intervals(source: Path, info: dict, cache: Path, threshold: float, *, progress=None) -> list:
    """Detect speech on the video's own audio. The ONNX weights ship in the wheel."""
    if not 0 < threshold < 1:
        raise ValueError("VAD threshold must be between 0 and 1.")
    key = dict(source_sha256=info["sha256"], model="silero-vad-6.2.0", threshold=threshold,
               min_speech_duration_ms=96, min_silence_duration_ms=120, speech_pad_ms=0)
    if cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        if cached.get("settings") == key:
            print("Reusing local Silero speech intervals.", flush=True)
            return cached["speech"]

    import torch
    from silero_vad import get_speech_timestamps, load_silero_vad

    print("Detecting speech locally with Silero VAD...", flush=True)
    last_percent = -1

    def report(value):
        nonlocal last_percent
        percent = min(100, int(value))
        if progress and percent != last_percent:
            last_percent = percent
            progress(percent)

    duration = info["frames"] / float(Fraction(info["fps"]))
    with tempfile.TemporaryDirectory(dir=cache.parent) as temp:
        pcm = Path(temp) / "mono.f32"
        decode_pcm(source, info["audio_stream"], 16000, 1, pcm,
                   on_update=lambda us: report(15 * us / (duration * 1e6)))
        size = pcm.stat().st_size // 4
        if not size:
            raise ValueError("FFmpeg decoded no audio.")
        audio = torch.from_file(str(pcm), size=size, dtype=torch.float32)
        cancelled = False
        try:
            segments = get_speech_timestamps(
                audio, load_silero_vad(onnx=True), sampling_rate=16000, threshold=threshold,
                min_speech_duration_ms=key["min_speech_duration_ms"],
                min_silence_duration_ms=key["min_silence_duration_ms"], speech_pad_ms=0,
                progress_tracking_callback=lambda pct: report(15 + .85 * pct),
            )
        except InterruptedError:
            # Release the mapped audio and Silero's tensor views before Windows cleanup.
            cancelled = True
        finally:
            del audio
        if cancelled:
            raise InterruptedError()
    intervals = [[s["start"] / 16000, s["end"] / 16000] for s in segments]
    if not intervals:
        raise ValueError("Silero detected no speech. Refusing to auto-cut.")
    save_json(cache, dict(settings=key, speech=intervals))
    return intervals

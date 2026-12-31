"""Create one self-contained edit project from a video, with optional cloud stages."""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from lecturecut.gemini.decisions import read_cache, score_transcript, sentences
from lecturecut.editing import edit
from lecturecut.gemini.gemini_keys import configured_key
from lecturecut.media import decode_pcm, run_ffmpeg, save_json, sha256, video_info
from lecturecut.editing.render import RATE, export_timeline
from lecturecut.editing.semantic import apply_scores
from lecturecut.subtitles.subtitle_builder import cues_to_srt, cues_to_vtt, extract_words, group_words_into_cues, transcript_text
from lecturecut.editing.timeline import load_timeline


@dataclass(frozen=True)
class VideoSettings:
    video: Path
    folder: Path
    raw: Path | None = None
    language: str = ""
    chunk_minutes: int = 45
    diarize: bool = False
    min_silence: float = 1.2
    padding: float = .18
    vad_threshold: float = .45
    offset_ms: int = 0
    semantic: bool = True
    scores: Path | None = None
    threshold: float = .95
    render: bool = False
    preset: str = "veryfast"
    crf: int = 19
    max_chars: int = 42
    max_lines: int = 2
    silence_speed: float = 0
    transcript_only: bool = False
    upgrade: bool = False
    move_video: bool = True
    slide_project_digest: str = ""
    embed_subtitles: bool = False
    burn_subtitles: bool = False

    def validate(self):
        if (self.embed_subtitles or self.burn_subtitles) and (self.transcript_only or not self.render):
            raise ValueError("Embedding or burning subtitles requires an MP4 export.")
        if self.slide_project_digest and (not self.transcript_only or self.move_video):
            raise ValueError("Adding a transcript must keep the slide recording in place.")
        if self.upgrade and (self.transcript_only or self.raw != self.folder / "raw.json"):
            raise ValueError("Creating an edit requires the project's original raw.json.")
        for path in (self.video, self.raw, self.scores):
            if path is not None and not path.is_file():
                raise ValueError(f"File not found: {path}")
        if self.folder.exists() and not self.folder.is_dir():
            raise ValueError("Choose a project folder, not a file.")
        if not 1 <= self.chunk_minutes <= 45 or (self.diarize and self.chunk_minutes > 15):
            raise ValueError("Use chunks of 1–45 minutes, or up to 15 with speaker detection.")
        if not (0 < self.vad_threshold < 1 and self.min_silence > 0 and self.padding >= 0
                and 0 <= self.threshold <= 1 and (self.silence_speed == 0 or 1 <= self.silence_speed <= 32)):
            raise ValueError("Check the silence and confidence settings.")
        if not all(shutil.which(exe) for exe in ("ffmpeg", "ffprobe")):
            raise RuntimeError("Install FFmpeg and ffprobe and add them to PATH.")


def suggested_folder(video: Path, reserved=()) -> Path:
    base = video.parent / f"{video.stem}_LectureCut"
    folder = base
    n = 2
    while folder.exists() or folder in reserved:
        folder = base.with_name(f"{base.name} ({n})")
        n += 1
    return folder


def _begin(settings, info):
    """Only reuse a partial project with exactly the same inputs and settings."""
    folder = settings.folder
    marker = folder / ".processing.json"
    signature = dict(settings=json.loads(json.dumps(asdict(settings), default=str)),
                     source=info["sha256"], raw=sha256(settings.raw) if settings.raw else None,
                     scores=sha256(settings.scores) if settings.scores else None)
    # Moving the video is a final filing choice, independent of cached processing.
    signature["settings"].pop("move_video")
    for key in ("silence_speed", "transcript_only", "upgrade", "slide_project_digest",
                "embed_subtitles", "burn_subtitles"):
        if not signature["settings"][key]:
            signature["settings"].pop(key)
    folder.mkdir(parents=True, exist_ok=True)
    if marker.is_file():
        if json.loads(marker.read_text(encoding="utf-8")) != signature:
            raise ValueError("This unfinished project has different settings or inputs. Choose an empty folder.")
    elif any(folder.iterdir()) and not (settings.upgrade or settings.slide_project_digest):
        raise ValueError("Choose a new or empty project folder to keep existing files safe.")
    else:
        if settings.slide_project_digest and any((folder / name).exists() for name in
                ("raw.json", "transcription.partial.json", "transcript.txt", "transcript.srt",
                 "transcript.vtt", "timeline.json", "explanations.json")):
            raise ValueError("This project already has transcript files. Link the existing transcript instead.")
        if settings.upgrade and any((folder / name).exists() for name in
                                    ("timeline.json", "decisions.json", "vad.json", "edited.mp4",
                                     "edited.srt", "edited.vtt")):
            raise ValueError("This folder already contains an edit. Open its timeline instead.")
        with marker.open("x", encoding="utf-8") as f:
            json.dump(signature, f)
    return marker


def _wait(seconds, update, reason="Waiting for Gemini’s rate limit to reset"):
    until = time.monotonic() + seconds
    while (remaining := until - time.monotonic()) > 0:
        update(f"{reason} · {math.ceil(remaining)}s")
        time.sleep(min(1., remaining))


def _overlap(local, remote, label, finishing):
    """Keep cloud requests and all UI callbacks on the pipeline thread."""
    stopped = Event()
    percent = 0

    def track(value):
        nonlocal percent
        if stopped.is_set():
            raise InterruptedError()
        percent = min(100, int(value))

    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(local, track)

        def annotate(message):
            if task.done():
                task.result()  # Surface local errors before further requests.
                return message
            return f"{message} · {label} {percent}%"

        try:
            result = remote(annotate)
            while not task.done():
                finishing(percent, f"{label} {percent}%")
                wait([task], timeout=.25)
            return result, task.result()
        finally:
            stopped.set()


def _transcribe(settings, info, raw, report, api_key):
    """Extract aligned audio only. A partial checkpoint never passes as a final transcript."""
    from lecturecut.gemini.decision_limits import (
        MAX_ATTEMPTS, BusyExhausted, FailedInteraction, TranscriptionBudget, retry_busy,
    )
    from lecturecut.gemini.transcribe import (
        FAILED_STATUSES, PendingInteraction, fetch_interaction, get_media_duration, transcribe_audio,
    )

    checkpoint = settings.folder / "transcription.partial.json"
    state = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {"chunks": []}
    duration = info["frames"] / float(Fraction(info["fps"]))
    with tempfile.TemporaryDirectory(dir=settings.folder) as temp:
        report(0, "Extracting audio")
        # The FLAC segment muxer can put the entire recording's duration in the last
        # file. Split on exact PCM sample boundaries and encode each upload separately.
        run_ffmpeg(["-i", str(settings.video.resolve()), "-map", f"0:{info['audio_stream']}",
                    "-map_metadata", "-1", "-map_chapters", "-1",
                    "-af", "aresample=16000:async=1:first_pts=0,asetnsamples=n=1600:p=0",
                    "-ac", "1", "-c:a", "pcm_s16le",
                    "-f", "segment", "-segment_time", str(settings.chunk_minutes * 60),
                    "-reset_timestamps", "1", str(Path(temp) / "chunk_%05d.wav")],
                   on_update=lambda us: report(min(.12, .12 * us / (duration * 1e6)), "Extracting audio"))
        parts = sorted(Path(temp).glob("chunk_*.wav"))
        if not parts or len(state["chunks"]) > len(parts):
            raise ValueError("Could not verify the extracted audio chunks.")
        offset = 0.
        for i, part in enumerate(parts):
            length = get_media_duration(part)
            if not length or length <= 0 or not math.isfinite(length):
                raise ValueError(f"Could not measure {part.name}.")
            if i < len(state["chunks"]):
                offset += length
                continue

            def update(text):
                report(.12 + .88 * i / len(parts), f"Audio {i+1}/{len(parts)} · {text}")

            def status(interaction_id, value):
                if value in FAILED_STATUSES:
                    state.pop("pending", None)
                    save_json(checkpoint, state)
                elif state.get("pending") != interaction_id:
                    state["pending"] = interaction_id
                    save_json(checkpoint, state)
                update(value.replace("_", " ").capitalize())

            budget = TranscriptionBudget(api_key=api_key, wait=lambda s: _wait(s, update),
                                         retry_wait=lambda s: _wait(s, update, "Gemini busy · Retrying"))
            response = None
            attempts = MAX_ATTEMPTS
            try:
                if state.get("pending"):
                    update("Resuming transcription")
                    try:
                        response = fetch_interaction(state["pending"], on_status=status, api_key=api_key, budget=budget)
                    except FailedInteraction as exc:
                        # The previous run cleaned up its upload. Replace only a confirmed failure.
                        if not retry_busy(exc, budget, 1):
                            raise
                        attempts -= 1
                if response is None:
                    upload = part.with_suffix(".flac")
                    update("Preparing upload")
                    run_ffmpeg(["-i", str(part), "-c:a", "flac", str(upload)])
                    update("Transcribing with Gemini")
                    response = transcribe_audio(
                        upload, fallback_model=None, diarize=settings.diarize, api_key=api_key,
                        language_codes=[settings.language] if settings.language else None,
                        on_status=status, budget=budget, duration=length, max_attempts=attempts,
                    )
            except (BusyExhausted, PendingInteraction) as exc:
                raise RuntimeError(f"Audio {i+1}/{len(parts)} · {exc} "
                                   "Retry in the same project folder to resume.") from exc
            state["chunks"].append(dict(index=i, offset_seconds=offset, response=response))
            state.pop("pending", None)
            save_json(checkpoint, state)
            offset += length
    save_json(raw, state)
    checkpoint.unlink(missing_ok=True)


def _check_slide_project(settings, info):
    if settings.slide_project_digest:
        path = settings.folder / "project.json"
        data = load_timeline(path)
        if (sha256(path) != settings.slide_project_digest or data.get("stage") != "slides"
                or data.get("words") or data["source"]["sha256"] != info["sha256"]):
            raise ValueError("The slide project or recording changed. Reopen the project.")


def _prepare_slide_transcript(settings, info, raw, progress, api_key, warning):
    """Scan an unassigned deck while the pipeline thread handles Gemini and its checkpoints."""
    from lecturecut.slides.slides import SlideTrack

    track = SlideTrack(settings.folder / "project.json", info)
    alignment = track.alignment

    def transcribe(annotate):
        if not raw.exists():
            _transcribe(settings, info, raw, lambda p, msg: progress(1 + int(90*p), annotate(msg)), api_key)

    if not alignment.decks or alignment.scanned or any(v.page for v in alignment.visits):
        transcribe(lambda msg: msg)
        return

    def scan_slides(report):
        try:
            from lecturecut.slides.slide_match import scan
            result = scan(settings.video, info["video_stream"], track, lambda pct, msg: report(pct))
        except InterruptedError:
            raise
        except Exception as exc:
            # Keep a paid transcription usable even if a PDF is missing or decoding failed.
            return str(exc) or type(exc).__name__
        # A long transcription may still be pending or fail later. Commit the
        # independent slide track now so a retry can skip this completed scan.
        _check_slide_project(settings, info)
        track.change(result)

    if raw.exists():
        error = scan_slides(lambda pct: progress(1 + int(.9*pct), f"Matching slides {pct}%"))
    else:
        _, error = _overlap(scan_slides, transcribe, "Matching slides",
                            lambda pct, msg: progress(91 + int(.02*pct), msg))
    progress(93, "Finishing slide matching")
    if error:
        (warning or print)(f"Slide matching failed. Retry Match video in Slides.\n{error}")


def _finish_transcript(settings, info, raw):
    folder = settings.folder
    words = extract_words(json.loads(raw.read_text(encoding="utf-8-sig")))
    if not words:
        raise ValueError("Transcript has no timed words.")
    duration = info["frames"] / float(Fraction(info["fps"]))
    offset = settings.offset_ms / 1000
    for word in words:
        if not -.5 <= word.start + offset <= word.end + offset <= duration + .5:
            raise ValueError("Word outside recording. Check the source and time correction.")
        word.start = min(duration - .001, max(0., word.start + offset))
        word.end = min(duration, max(word.start + .001, word.end + offset))
    source = settings.video.resolve()
    try:
        info["path"] = Path(os.path.relpath(source, folder)).as_posix()
    except ValueError:
        info["path"] = str(source)
    layout = dict(max_chars_per_line=settings.max_chars, max_lines=settings.max_lines,
                  include_speakers=settings.diarize or any(w.speaker for w in words))
    cues = group_words_into_cues(words, media_duration=duration, **layout)
    data = dict(version=1, stage="transcript", source=info, transcript_sha256=sha256(raw),
                settings=dict(offset_ms=settings.offset_ms), cuts=[], words=[asdict(w) for w in words],
                output=layout)
    text = transcript_text(data["words"], layout["include_speakers"])
    for ext, content in (("txt", text + "\n"), ("srt", cues_to_srt(cues)), ("vtt", cues_to_vtt(cues))):
        (folder / f"transcript.{ext}").write_text(content, encoding="utf-8")
    project = folder / "project.json"
    _check_slide_project(settings, info)
    save_json(project, data)
    return project


def _check_upgrade(settings, info):
    project = load_timeline(settings.folder / "project.json")
    if project.get("stage") != "transcript" or sha256(settings.raw) != project["transcript_sha256"]:
        raise ValueError("The original transcript has changed. Reopen the matching project.")
    source = project["source"]
    if source["video_stream"] is None:
        def duration(s):
            return s["frames"] / float(Fraction(s["fps"]))
        if abs(duration(source) - duration(info)) > 1:
            raise ValueError("Select the matching video. Durations differ by more than one second.")
    elif source["sha256"] != info["sha256"]:
        raise ValueError("The recording has changed since transcription.")
    return project


def _copy_video(src, dst):
    shutil.copyfileobj(src, dst, length=1024 * 1024)
    dst.flush()
    os.fsync(dst.fileno())


def _move_video(source, path):
    """Keep the original accessible until its new location is committed."""
    data = load_timeline(path)
    folder = path.parent.resolve()
    if source.parent == folder or data["source"]["video_stream"] is None:
        return
    target = folder / source.name
    n = 1
    while target.name.casefold() == "edited.mp4" or os.path.lexists(target):
        extra = "" if n == 1 else f" {n}"
        target = folder / f"{source.stem} (original{extra}){source.suffix}"
        n += 1
    initial = source.stat()
    with ExitStack() as rollback:
        try:
            # A same-volume hard link avoids copying multi-gigabyte recordings.
            os.link(source, target)
        except FileExistsError:
            raise
        except OSError:
            # Different drives and filesystems without hard links.
            with source.open("rb") as src, target.open("xb") as dst:
                rollback.callback(target.unlink)
                _copy_video(src, dst)
            shutil.copystat(source, target)
        else:
            rollback.callback(target.unlink)
        if sha256(target) != data["source"]["sha256"]:
            raise ValueError("The video changed or the copy could not be verified.")
        current = source.stat()
        if not os.path.samestat(initial, current) or initial.st_mtime_ns != current.st_mtime_ns:
            raise ValueError("The original video changed while filing the project.")
        data["source"]["path"] = target.name
        save_json(path, data)
        rollback.pop_all()
    source.unlink()


def file_project_video(video, path, warning=None):
    """A locked video must not turn a successfully saved project into a failed job."""
    try:
        _move_video(Path(video).resolve(), path)
    except (OSError, ValueError) as exc:
        message = f"Project saved, but moving the original video did not finish. Check both locations.\n{exc}"
        (warning or print)(message)


def _finish_project(settings, path, marker, progress, warning, *, move=True):
    marker.unlink()
    if move and settings.move_video:
        file_project_video(settings.video, path, warning)
    progress(100, "Transcript ready" if settings.transcript_only else "Project ready")
    return path


def process_video(settings: VideoSettings, progress, *, api_key=None, warning=None) -> Path:
    """Run on a worker. Progress reports (percent, stage) and may raise InterruptedError."""
    progress(0, "Checking recording and settings")
    settings.validate()
    folder = settings.folder
    raw = folder / "raw.json"
    timeline = folder / "timeline.json"
    cache = folder / "decisions.json"
    info = video_info(settings.video.resolve(), allow_audio=settings.transcript_only)
    _check_slide_project(settings, info)
    project = _check_upgrade(settings, info) if settings.upgrade else None
    needs_scores = not settings.transcript_only and settings.semantic and not settings.scores
    if not api_key and (settings.raw is None or needs_scores):
        api_key = configured_key()[0]
    if not api_key and (
            (not settings.raw and not raw.exists()) or
            (needs_scores and not cache.exists())):
        raise ValueError("Add a Gemini API key or select saved inputs for offline processing.")
    marker = _begin(settings, info)

    # Allocate more of the bar to the stages that actually run for this project.
    weights = [3 if settings.raw or raw.exists() else 45, 20,
               (2 if settings.scores else 22) if settings.semantic else 0,
               45 if settings.render else 3]

    def stage(index, portion, message):
        fraction = (sum(weights[:index]) + weights[index] * portion) / sum(weights)
        progress(1 + int(98 * fraction), message)

    stage(0, 0, "Reading transcript")
    speech = None
    if settings.raw:
        if not raw.exists() or sha256(raw) != sha256(settings.raw):
            shutil.copyfile(settings.raw, raw)
    if settings.slide_project_digest:
        _prepare_slide_transcript(settings, info, raw, progress, api_key, warning)
    elif not raw.exists() and settings.transcript_only:
        _transcribe(settings, info, raw, lambda p, msg: progress(1 + int(90*p), msg), api_key)
    elif not raw.exists():
        def detect(track):
            return edit.speech_intervals(settings.video.resolve(), info, folder / "vad.json",
                                         settings.vad_threshold, progress=track)

        def transcribe(annotate):
            _transcribe(settings, info, raw, lambda p, msg: stage(0, p, annotate(msg)), api_key)

        _, speech = _overlap(detect, transcribe, "Silero speech detection",
                             lambda pct, msg: stage(1, pct / 100, msg))

    if settings.transcript_only:
        progress(94, "Writing full text and synchronized subtitles")
        path = _finish_transcript(settings, info, raw)
        return _finish_project(settings, path, marker, progress, warning)

    stage(1, 1 if speech is not None else 0,
          "Aligning transcript" if speech is not None else "Detecting speech with Silero")
    if not timeline.exists():
        args = SimpleNamespace(video=settings.video, from_json=raw, out_dir=folder, replace_timeline=False,
                               min_silence=settings.min_silence, padding=settings.padding, silence_speed=settings.silence_speed,
                               offset_ms=settings.offset_ms, vad_threshold=settings.vad_threshold)
        edit.analyze(args, info=info, speech=speech,
                     progress=lambda pct: stage(1, pct / 100, f"Silero speech detection · {pct}%"))
    data = load_timeline(timeline)
    if (data["source"]["sha256"] != info["sha256"] or data["transcript_sha256"] != sha256(raw)
            or (folder / data["source"]["path"]).resolve() != settings.video.resolve()):
        raise ValueError("The unfinished timeline has different inputs. Choose a new project folder.")

    if "output" not in data:
        data["output"] = dict(preset=settings.preset, crf=settings.crf,
                              embed_subtitles=settings.embed_subtitles, burn_subtitles=settings.burn_subtitles,
                              max_chars_per_line=settings.max_chars, max_lines=settings.max_lines,
                              include_speakers=project["output"]["include_speakers"] if project else settings.diarize)
        save_json(timeline, data)
    with ExitStack() as stack:
        _score_and_export(settings, data, stage, api_key, stack)
    if settings.upgrade:
        project["stage"] = "edited"
        save_json(folder / "project.json", project)
    # An existing video transcript may already be open in the player. Preserve
    # its original filing choice. Only a newly linked video needs moving.
    return _finish_project(settings, timeline, marker, progress, warning,
                           move=not project or project["source"]["video_stream"] is None)


def _score_and_export(settings, data, stage, api_key, stack):
    folder = settings.folder
    timeline = folder / "timeline.json"
    raw = folder / "raw.json"
    cache = folder / "decisions.json"
    pcm = None
    if settings.semantic and "semantic" not in data:
        stage(2, 0, "Checking semantic scores")
        original = sha256(timeline)
        if settings.scores:
            scores = read_cache(settings.scores, data, sentences(data["words"]))
            save_json(cache, scores)
        else:
            def score(annotate):
                fraction = 0.

                def scored(done, total):
                    nonlocal fraction
                    fraction = done / total
                    stage(2, fraction, annotate(f"Gemini Decision 2 · {done:,} / {total:,} sentences"))

                def countdown(msg):
                    stage(2, fraction, annotate(msg))

                return score_transcript(raw, data, cache, api_key=api_key, progress=scored,
                                        wait=lambda s: _wait(s, countdown),
                                        retry_wait=lambda s: _wait(s, countdown, "Gemini service error · Retrying"))

            if settings.render:
                temp = stack.enter_context(tempfile.TemporaryDirectory(dir=folder))
                pcm = Path(temp) / "source.f32"
                info = data["source"]
                duration = info["frames"] / float(Fraction(info["fps"]))

                def prepare(track):
                    decode_pcm(settings.video.resolve(), info["audio_stream"], RATE, info["channels"],
                               pcm, on_update=lambda us: track(us / (duration * 1e4)))

                scores, _ = _overlap(prepare, score, "Preparing export audio",
                                     lambda pct, msg: stage(2, 1, msg))
            else:
                scores = score(lambda msg: msg)
        vad = json.loads((folder / "vad.json").read_text(encoding="utf-8"))
        apply_scores(data, scores, settings.threshold, speech=vad["speech"])
        if original != sha256(timeline):
            raise ValueError("The timeline changed during scoring. Reopen it before applying scores.")
        save_json(timeline, data)

    stage(3, 0, "Preparing synchronized subtitles")
    if any((folder / f"edited.{ext}").exists() for ext in ("mp4", "srt", "vtt")):
        raise ValueError("An export already exists. Open the timeline to review it.")
    export_timeline(timeline, data, folder / "edited.mp4", subtitles_only=not settings.render,
                    **output_options(data), prepared_pcm=pcm,
                    progress=lambda pct, text: stage(3, pct / 100, text))


def output_options(data: dict) -> dict:
    """Keep the player's preview and subsequent exports on the project's settings."""
    saved = data.get("output", {})
    options = {k: saved[k] for k in ("max_chars_per_line", "max_lines", "include_speakers") if k in saved}
    return dict(preset=saved.get("preset", "veryfast"), crf=saved.get("crf", 19),
                embed_subtitles=saved.get("embed_subtitles", False),
                burn_subtitles=saved.get("burn_subtitles", False), subtitle_settings=options)

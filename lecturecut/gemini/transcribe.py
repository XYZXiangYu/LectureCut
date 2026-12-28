"""CLI to transcribe audio with Gemini Transcribe 1 and generate SRT/VTT subtitles."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from google import genai
from lecturecut.gemini.gemini_keys import ENDPOINT, configured_key, media_environment, safe_error
from lecturecut.media import NO_WINDOW, probe, run_ffmpeg
from lecturecut.subtitles.subtitle_options import add_subtitle_options, subtitle_options

from lecturecut.subtitles.subtitle_builder import (
    _to_plain,
    cues_to_srt,
    cues_to_vtt,
    extract_words,
    group_words_into_cues,
)


ESTIMATED_TOKENS_PER_SECOND = 30.0  # ~25-30 audio tokens/sec


class TokenRateLimiter:
    """Rolling 60-second token-per-minute (TPM) pacer to avoid 429 rate limits."""

    def __init__(self, tpm_limit: int, window_seconds: float = 65.0) -> None:
        self.tpm_limit = tpm_limit
        self.window_seconds = window_seconds
        self._events: list[tuple[float, int]] = []

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        self._events = [(ts, tok) for ts, tok in self._events if ts > cutoff]

    def wait_for_budget(self, estimated_tokens: int, *, wait=None) -> None:
        if self.tpm_limit <= 0:
            return
        while True:
            now = time.monotonic()
            self._prune(now)
            used = sum(tok for _, tok in self._events)
            # If no recent requests are in the window, allow this request through even if > limit
            if not self._events or used + estimated_tokens <= self.tpm_limit:
                self._events.append((now, estimated_tokens))
                return
            oldest_ts = self._events[0][0]
            wait_sec = max(1.0, (oldest_ts + self.window_seconds) - now)
            print(
                f"  TPM pacer: {used:,} + {estimated_tokens:,} > {self.tpm_limit:,} TPM. "
                f"Waiting {int(round(wait_sec))}s for the 1-minute window to reset...",
                flush=True,
            )
            (wait or time.sleep)(wait_sec)


def _wait_for_file_active(client: genai.Client, audio_file: Any) -> Any:
    """Wait until an uploaded file finishes server-side processing."""
    while getattr(audio_file, "state", None) and str(audio_file.state).upper().endswith("PROCESSING"):
        print("  Waiting for uploaded file to become ACTIVE...", flush=True)
        time.sleep(2)
        audio_file = client.files.get(name=audio_file.name)
    state = str(getattr(audio_file, "state", "") or "").upper()
    if state.endswith("FAILED"):
        raise RuntimeError(f"Uploaded file processing failed: {audio_file.name}")
    return audio_file


def _poll_interaction(client: genai.Client, interaction_id: str, poll_interval: float = 5.0,
                      *, on_status=None) -> Any:
    """Poll a background interaction until it completes."""
    started = time.monotonic()
    while True:
        interaction = client.interactions.get(interaction_id)
        status = str(getattr(interaction, "status", "unknown")).lower()
        elapsed = int(time.monotonic() - started)
        print(f"  [{elapsed:3d}s] Status: {status}", flush=True)
        if on_status:
            on_status(interaction_id, status)
        if status == "completed":
            return interaction
        if status in {"failed", "cancelled"}:
            details = _to_plain(interaction)
            error_info = details.get("error") or details
            raise RuntimeError(
                f"Transcription ended with status: {status}\n"
                f"Details: {json.dumps(error_info, indent=2, ensure_ascii=False)}"
            )
        time.sleep(poll_interval)


def _run_model_interaction(
    client: genai.Client,
    *,
    model: str,
    audio_file: Any,
    transcription_config: dict[str, Any],
    background: bool,
    max_attempts: int,
    on_status=None,
    wait=None,
    retry_wait=None,
) -> dict[str, Any]:
    """Run a single model interaction with transient retry and optional background polling."""
    request_kwargs: dict[str, Any] = {
        "model": model,
        "input": [
            {
                "type": "audio",
                "uri": audio_file.uri,
                "mime_type": audio_file.mime_type,
            }
        ],
        "generation_config": {
            "transcription_config": transcription_config,
        },
    }
    if background:
        request_kwargs["background"] = True

    mode_label = "background" if background else "sync"
    print(f"Starting {model} ({mode_label}, verbatim + word timestamps)...", flush=True)

    delay = 5
    interaction = None
    for attempt in range(1, max_attempts + 1):
        try:
            interaction = client.interactions.create(**request_kwargs)
            break
        except Exception as exc:
            msg = str(exc).lower()
            limited = "429" in msg or "resource_exhausted" in msg
            is_transient = (
                "503" in msg
                or limited
                or "high demand" in msg
                or "service_unavailable" in msg
            )
            if not is_transient or attempt == max_attempts:
                raise
            print(
                f"  {model} busy (attempt {attempt}/{max_attempts}). Retrying in {delay}s...",
                flush=True,
            )
            pause = wait if limited else retry_wait or wait
            (pause or time.sleep)(delay)
            delay = min(delay * 2, 30)

    if background:
        print(f"Interaction ID: {interaction.id} (use --resume {interaction.id} if interrupted)", flush=True)
        if on_status:
            on_status(interaction.id, "submitted")
        interaction = _poll_interaction(client, interaction.id, on_status=on_status)

    return _to_plain(interaction)


def transcribe_audio(
    audio_path: Path,
    *,
    model: str = "gemini-transcribe-1",
    fallback_model: str | None = "gemini-3.5-transcribe",
    language_codes: list[str] | None = None,
    diarize: bool = False,
    background: bool = True,
    keep_remote: bool = False,
    on_status=None,
    wait=None,
    retry_wait=None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Upload audio to Gemini Files API and transcribe with word-level timestamps."""
    api_key = api_key or configured_key()[0]
    if not api_key:
        raise RuntimeError("Set the GEMINI_API_KEY environment variable for cloud transcription.")

    client = genai.Client(api_key=api_key, vertexai=False,
                          http_options={"api_version": "v1beta", "base_url": ENDPOINT})

    size_mb = audio_path.stat().st_size / (1024 * 1024)
    print(f"Uploading {audio_path.name} ({size_mb:.1f} MB)...", flush=True)
    # Windows commonly maps .flac to audio/x-flac. Use Gemini's canonical MIME type.
    config = {"mime_type": "audio/flac"} if audio_path.suffix.lower() == ".flac" else None
    audio_file = client.files.upload(file=str(audio_path), config=config)

    mode_config: dict[str, Any] = {
        "type": "verbatim",
        "timestamp_granularities": ["word"],
    }
    if diarize:
        mode_config["diarization_mode"] = "speaker"

    transcription_config: dict[str, Any] = {"mode": mode_config}
    if language_codes:
        transcription_config["language_codes"] = language_codes

    models_to_try = [model]
    if fallback_model and fallback_model != model:
        models_to_try.append(fallback_model)

    try:
        audio_file = _wait_for_file_active(client, audio_file)
        last_exc: Exception | None = None
        for idx, candidate_model in enumerate(models_to_try):
            has_fallback = idx < len(models_to_try) - 1
            try:
                return _run_model_interaction(
                    client,
                    model=candidate_model,
                    audio_file=audio_file,
                    transcription_config=transcription_config,
                    background=background,
                    max_attempts=2 if has_fallback else 5,
                    on_status=on_status, wait=wait, retry_wait=retry_wait,
                )
            except InterruptedError:
                raise
            except Exception as exc:
                last_exc = exc
                if has_fallback:
                    next_model = models_to_try[idx + 1]
                    print(
                        f"  {candidate_model} failed ({safe_error(exc, api_key)}). Falling back to {next_model}...",
                        flush=True,
                    )
                else:
                    raise
        assert last_exc is not None
        raise last_exc
    finally:
        if not keep_remote:
            try:
                client.files.delete(name=audio_file.name)
            except Exception:
                pass


def get_media_duration(media_path: Path) -> float | None:
    """Return media duration in seconds using ffprobe, or None if unavailable."""
    if not shutil.which("ffprobe"):
        return None
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=False,
        creationflags=NO_WINDOW,
        env=media_environment(),
    )
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


def split_audio_into_chunks(media_path: Path, chunk_seconds: int, out_dir: Path) -> list[tuple[Path, float]]:
    """Split audio into chunks using ffmpeg and return [(chunk_path, start_offset_seconds), ...]."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError(
            "ffmpeg is required to split long audio files into chunks, but was not found on PATH."
        )

    ext = media_path.suffix.lower() or ".mp3"
    pattern = out_dir / f"chunk_%04d{ext}"
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(media_path),
        "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
        "-f",
        "segment",
        "-segment_time",
        str(chunk_seconds),
        "-reset_timestamps",
        "1",
        "-c",
        "copy",
        str(pattern),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False, env=media_environment())
    if result.returncode != 0:
        # Fallback to MP3 re-encode if stream copy fails for this container/codec
        pattern = out_dir / "chunk_%04d.mp3"
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(media_path),
            "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
            "-f",
            "segment",
            "-segment_time",
            str(chunk_seconds),
            "-reset_timestamps",
            "1",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(pattern),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, env=media_environment())
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed to split audio:\n{result.stderr}")

    chunk_files = sorted(out_dir.glob("chunk_*"))
    chunks_with_offsets: list[tuple[Path, float]] = []
    offset = 0.0
    for chunk_file in chunk_files:
        chunks_with_offsets.append((chunk_file, offset))
        dur = get_media_duration(chunk_file)
        offset += dur if dur is not None else float(chunk_seconds)
    return chunks_with_offsets


def transcribe_with_chunking(
    audio_path: Path,
    *,
    model: str = "gemini-transcribe-1",
    fallback_model: str | None = "gemini-3.5-transcribe",
    language_codes: list[str] | None = None,
    diarize: bool = False,
    background: bool = True,
    chunk_minutes: float = 45.0,
    tpm_limit: int = 95_000,
    save_raw: Path | None = None,
) -> dict[str, Any]:
    """Transcribe an audio file, automatically splitting into chunks if longer than chunk_minutes."""
    chunk_seconds = int(round(chunk_minutes * 60)) if chunk_minutes > 0 else 0
    duration = get_media_duration(audio_path)

    if chunk_seconds <= 0 or duration is None or duration <= chunk_seconds:
        # A short clip bypasses the segmenter. Never upload an unchecked video container.
        with tempfile.TemporaryDirectory(prefix="lecture_audio_") as tmp_dir:
            streams = probe(audio_path)["streams"]
            if not any(s["codec_type"] == "audio" for s in streams):
                raise ValueError("The selected file has no audio stream.")
            if len(streams) > 1:
                extracted = Path(tmp_dir) / "audio.flac"
                run_ffmpeg(["-i", str(audio_path), "-map", "0:a:0", "-map_metadata", "-1",
                            "-map_chapters", "-1", "-ac", "1", "-ar", "16000", "-c:a", "flac", str(extracted)])
                audio_path = extracted
            raw_data = transcribe_audio(
                audio_path,
                model=model,
                fallback_model=fallback_model,
                language_codes=language_codes,
                diarize=diarize,
                background=background,
            )
        if save_raw:
            save_raw.write_text(json.dumps(raw_data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Saved raw response to {save_raw}", flush=True)
        return raw_data

    print(
        f"Audio duration is {duration / 60:.1f} min (> {chunk_minutes:g} min). "
        f"Splitting into {chunk_minutes:g}-minute chunks to stay under token limits...",
        flush=True,
    )
    limiter = TokenRateLimiter(tpm_limit=tpm_limit)
    chunk_results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="gemini_sub_chunks_") as tmp_dir:
        chunks = split_audio_into_chunks(audio_path, chunk_seconds, Path(tmp_dir))
        total = len(chunks)
        for idx, (chunk_path, offset_sec) in enumerate(chunks, start=1):
            chunk_dur = get_media_duration(chunk_path) or float(chunk_seconds)
            est_tokens = int(round(chunk_dur * ESTIMATED_TOKENS_PER_SECOND))
            print(
                f"\n--- Chunk {idx}/{total} (offset {offset_sec / 60:.1f} min, ~{est_tokens:,} tokens) ---",
                flush=True,
            )
            limiter.wait_for_budget(est_tokens)
            chunk_raw = transcribe_audio(
                chunk_path,
                model=model,
                fallback_model=fallback_model,
                language_codes=language_codes,
                diarize=diarize,
                background=background,
            )
            chunk_results.append(
                {
                    "index": idx - 1,
                    "offset_seconds": offset_sec,
                    "response": chunk_raw,
                }
            )
            # Save progress after each chunk so completed work isn't lost if a later chunk fails
            if save_raw:
                save_raw.write_text(
                    json.dumps({"chunks": chunk_results}, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                print(f"Saved progress ({idx}/{total} chunks) to {save_raw}", flush=True)

    return {"chunks": chunk_results}


def fetch_interaction(interaction_id: str, *, on_status=None, api_key=None) -> dict[str, Any]:
    """Resume polling an existing background interaction by ID."""
    api_key = api_key or configured_key()[0]
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set.")
    client = genai.Client(api_key=api_key, vertexai=False,
                          http_options={"api_version": "v1beta", "base_url": ENDPOINT})
    print(f"Resuming interaction {interaction_id}...", flush=True)
    interaction = _poll_interaction(client, interaction_id, on_status=on_status)
    return _to_plain(interaction)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Transcribe audio with Gemini Transcribe 1 and create SRT/VTT subtitles."
    )
    parser.add_argument(
        "input_file",
        type=Path,
        nargs="?",
        default=None,
        help="Path to an audio/video file, OR a saved raw JSON file when using --from-json.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output subtitle path (default: <input_stem>.srt or .vtt).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default="gemini-transcribe-1",
        help="Primary model name (default: gemini-transcribe-1).",
    )
    parser.add_argument(
        "--fallback-model",
        type=str,
        default="gemini-3.5-transcribe",
        help="Fallback model if primary fails (default: gemini-3.5-transcribe, or 'none' to disable).",
    )
    parser.add_argument(
        "--no-fallback",
        action="store_true",
        help="Disable fallback model.",
    )
    parser.add_argument(
        "--format",
        choices=["srt", "vtt"],
        default="srt",
        help="Subtitle output format (default: srt).",
    )
    parser.add_argument(
        "--language",
        action="append",
        dest="languages",
        help="Optional BCP-47 language hint (e.g. en-US, es-ES). Can be passed multiple times.",
    )
    parser.add_argument(
        "--diarize",
        action="store_true",
        help="Enable speaker diarization (supported for audio <= 15 minutes).",
    )
    parser.add_argument(
        "--chunk-minutes",
        type=float,
        default=45.0,
        help="Auto-split audio longer than this many minutes using ffmpeg (default: 45, 0 to disable).",
    )
    parser.add_argument(
        "--tpm-limit",
        type=int,
        default=95_000,
        help="Rolling 1-minute token budget for pacing chunks (default: 95000, 0 to disable).",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Use synchronous mode instead of background polling (only recommended for short clips).",
    )
    parser.add_argument(
        "--resume",
        type=str,
        default=None,
        help="Resume polling an existing background interaction ID without re-uploading.",
    )
    parser.add_argument(
        "--save-raw",
        type=Path,
        default=None,
        help="Save raw API JSON response to this file so you can re-tune subtitles without re-calling the API.",
    )
    parser.add_argument(
        "--from-json",
        action="store_true",
        help="Skip the API call and convert an already-saved raw JSON file into subtitles.",
    )
    add_subtitle_options(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.resume:
        raw_data = fetch_interaction(args.resume)
        if args.save_raw:
            args.save_raw.write_text(json.dumps(raw_data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Saved raw response to {args.save_raw}")
        default_stem = Path(args.resume)
    else:
        if args.input_file is None:
            print("Error: Provide an input_file or use --resume <interaction_id>.", file=sys.stderr)
            return 1
        if not args.input_file.exists():
            print(f"Error: File not found: {args.input_file}", file=sys.stderr)
            return 1
        default_stem = args.input_file

        if args.from_json:
            raw_data = json.loads(args.input_file.read_text(encoding="utf-8"))
        else:
            fallback = (
                None
                if args.no_fallback or not args.fallback_model or args.fallback_model.lower() == "none"
                else args.fallback_model
            )
            raw_data = transcribe_with_chunking(
                args.input_file,
                model=args.model,
                fallback_model=fallback,
                language_codes=args.languages,
                diarize=args.diarize,
                background=not args.sync,
                chunk_minutes=args.chunk_minutes,
                tpm_limit=args.tpm_limit,
                save_raw=args.save_raw,
            )

    words = extract_words(raw_data)
    if not words:
        debug_path = args.save_raw or default_stem.with_suffix(".raw.json")
        if not args.from_json:
            debug_path.write_text(json.dumps(raw_data, indent=2, ensure_ascii=False), encoding="utf-8")
        print(
            f"Warning: No word-level timestamps were found in the response.\n"
            f"Inspect {debug_path} to verify the response fields.",
            file=sys.stderr,
        )
        return 2

    cues = group_words_into_cues(words, **subtitle_options(args))

    subtitle_text = cues_to_srt(cues) if args.format == "srt" else cues_to_vtt(cues)
    output_path = args.output or default_stem.with_suffix(f".{args.format}")
    output_path.write_text(subtitle_text, encoding="utf-8")
    print(f"Wrote {len(cues)} subtitle cues ({len(words)} words) to {output_path}")
    return 0


def run():
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(safe_error(exc, configured_key()[0]), file=sys.stderr)
        raise SystemExit(1) from None

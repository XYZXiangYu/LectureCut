"""CLI to transcribe audio with Gemini Transcribe 1 and generate SRT/VTT subtitles."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from google import genai
from lecturecut.gemini.decision_limits import (
    MAX_ATTEMPTS, TRANSCRIBE_TPM, FailedInteraction, QuotaExhausted, TranscriptionBudget, api_request,
)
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
FAILED_STATUSES = {"failed", "cancelled", "incomplete", "budget_exceeded"}


class PendingInteraction(RuntimeError):
    """An accepted job could still be running. Do not send it to a fallback model."""


def _client(api_key):
    # One SDK attempt per reservation. All retries go through the visible, cancellable wait.
    return genai.Client(api_key=api_key, vertexai=False, http_options={
        "api_version": "v1beta", "base_url": ENDPOINT, "retry_options": {"attempts": 1},
    })


def _wait_for_file_active(client: genai.Client, audio_file: Any, budget) -> Any:
    """Wait until an uploaded file finishes server-side processing."""
    while getattr(audio_file, "state", None) and str(audio_file.state).upper().endswith("PROCESSING"):
        print("  Waiting for uploaded file to become ACTIVE...", flush=True)
        time.sleep(2)
        audio_file = api_request(lambda: client.files.get(name=audio_file.name), budget)
    state = str(getattr(audio_file, "state", "") or "").upper()
    if state.endswith("FAILED"):
        raise RuntimeError(f"Uploaded file processing failed: {audio_file.name}")
    return audio_file


def _poll_interaction(client: genai.Client, interaction_id: str, poll_interval: float = 5.0,
                      *, budget, on_status=None) -> Any:
    """Poll a background interaction until it completes."""
    started = time.monotonic()
    while True:
        interaction = api_request(lambda: client.interactions.get(interaction_id), budget)
        status = str(getattr(interaction, "status", "unknown")).lower()
        elapsed = int(time.monotonic() - started)
        print(f"  [{elapsed:3d}s] Status: {status}", flush=True)
        if on_status:
            on_status(interaction_id, status)
        if status == "completed":
            return interaction
        if status in FAILED_STATUSES:
            details = _to_plain(interaction)
            error = details.get("error") or (details.get("errors") or [{}])[0]
            failure = FailedInteraction(f"Transcription {status}. {json.dumps(error, ensure_ascii=False)}")
            failure.body = error
            if isinstance(error, dict):
                failure.code = error.get("code")
            raise failure
        if status not in {"queued", "in_progress", "pending", "processing", "running"}:
            raise PendingInteraction(f"Transcription returned an unexpected status ({status}).")
        time.sleep(poll_interval)


def _run_model_interaction(
    client: genai.Client,
    *,
    model: str,
    audio_file: Any,
    transcription_config: dict[str, Any],
    background: bool,
    max_attempts: int,
    budget,
    estimate: int,
    on_status=None,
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

    def complete(interaction):
        print(f"Interaction ID: {interaction.id} (use --resume {interaction.id} if interrupted)", flush=True)
        try:
            if on_status:
                on_status(interaction.id, "submitted")
            return _poll_interaction(client, interaction.id, budget=budget, on_status=on_status)
        except (FailedInteraction, InterruptedError, QuotaExhausted, PendingInteraction):
            raise
        except Exception as exc:
            raise PendingInteraction(f"Could not retrieve the submitted transcription. {exc}") from exc

    interaction = api_request(lambda: client.interactions.create(**request_kwargs), budget,
                              estimate=estimate, attempts=max_attempts, complete=complete if background else None)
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
    budget=None,
    duration: float | None = None,
    tpm_limit: int = TRANSCRIBE_TPM,
    max_attempts: int = MAX_ATTEMPTS,
) -> dict[str, Any]:
    """Upload audio to Gemini Files API and transcribe with word-level timestamps."""
    api_key = api_key or configured_key()[0]
    if not api_key:
        raise RuntimeError("Set the GEMINI_API_KEY environment variable for cloud transcription.")

    budget = budget or TranscriptionBudget(tpm=tpm_limit or sys.maxsize, api_key=api_key,
                                           wait=wait, retry_wait=retry_wait)
    duration = duration or get_media_duration(audio_path)
    estimate = (max(1, math.ceil(duration * ESTIMATED_TOKENS_PER_SECOND))
                if duration else min(TRANSCRIBE_TPM, budget.tpm))
    if estimate > budget.tpm:
        raise ValueError("This audio exceeds the configured token budget. Use shorter chunks.")
    budget.before_upload()
    size_mb = audio_path.stat().st_size / (1024 * 1024)
    print(f"Uploading {audio_path.name} ({size_mb:.1f} MB)...", flush=True)
    # Windows commonly maps .flac to audio/x-flac. Use Gemini's canonical MIME type.
    config = {"mime_type": "audio/flac"} if audio_path.suffix.lower() == ".flac" else None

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

    # Keep one active file for the entire retry loop, including background failures.
    with closing(_client(api_key)) as client:
        audio_file = api_request(lambda: client.files.upload(file=str(audio_path), config=config), budget)
        try:
            audio_file = _wait_for_file_active(client, audio_file, budget)
            for idx, candidate_model in enumerate(models_to_try):
                has_fallback = idx < len(models_to_try) - 1
                try:
                    return _run_model_interaction(
                        client,
                        model=candidate_model,
                        audio_file=audio_file,
                        transcription_config=transcription_config,
                        background=background,
                        max_attempts=2 if has_fallback else max_attempts,
                        on_status=on_status, budget=budget, estimate=estimate,
                    )
                except (InterruptedError, QuotaExhausted, PendingInteraction):
                    raise
                except Exception as exc:
                    if not has_fallback:
                        raise
                    print(f"  {candidate_model} failed ({safe_error(exc, api_key)}). "
                          f"Falling back to {models_to_try[idx + 1]}...", flush=True)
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
    tpm_limit: int = TRANSCRIBE_TPM,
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
                duration=duration,
                tpm_limit=tpm_limit,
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
            chunk_raw = transcribe_audio(
                chunk_path,
                duration=chunk_dur,
                tpm_limit=tpm_limit,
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


def fetch_interaction(interaction_id: str, *, on_status=None, api_key=None, budget=None) -> dict[str, Any]:
    """Resume polling an existing background interaction by ID."""
    api_key = api_key or configured_key()[0]
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set.")
    budget = budget or TranscriptionBudget(api_key=api_key)
    budget.before_resume()
    print(f"Resuming interaction {interaction_id}...", flush=True)
    with closing(_client(api_key)) as client:
        interaction = _poll_interaction(client, interaction_id, budget=budget, on_status=on_status)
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
        default=TRANSCRIBE_TPM,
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

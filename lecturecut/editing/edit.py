"""Lecture editor. Only 'score' can contact Gemini, using the existing transcript."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path

from lecturecut.gemini.decision_limits import DEFAULT_RPD, DEFAULT_RPM, DEFAULT_TPM
from lecturecut.gemini.decisions import read_cache, score_transcript, sentences
from lecturecut.media import save_json, sha256, speech_intervals, video_info
from lecturecut.editing.render import export_timeline
from lecturecut.editing.semantic import apply_scores, check_threshold, is_semantic, should_cut, summary
from lecturecut.subtitles.subtitle_options import add_subtitle_options, subtitle_options
from lecturecut.subtitles.subtitle_builder import extract_words, format_srt_time
from lecturecut.editing.timeline import correct_words, keep_segments, load_timeline, silence_cuts, timeline_segments


def analyze(args: argparse.Namespace, *, info=None, progress=None, speech=None) -> Path:
    source = args.video.resolve(strict=True)
    raw = args.from_json.resolve(strict=True)
    folder = args.out_dir.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "timeline.json"
    cache = folder / "vad.json"
    if path.exists() and not args.replace_timeline:
        raise ValueError(f"{path} exists. Choose a new --out-dir or use --replace-timeline.")
    for name in ("timeline.json", "vad.json", "edited.mp4", "edited.srt", "edited.vtt"):
        if (folder / name).resolve() in (source, raw):
            raise ValueError("Use a separate output directory for this input.")
    words = extract_words(json.loads(raw.read_text(encoding="utf-8-sig")))
    if not words:
        raise ValueError("Transcript has no timed words.")
    info = dict(info) if info is not None else video_info(source)
    try:
        info["path"] = Path(os.path.relpath(source, folder)).as_posix()
    except ValueError:  # Windows paths on different drives
        info["path"] = str(source)
    fps = Fraction(info["fps"])
    duration = float(info["frames"] / fps)
    if speech is None:
        speech = speech_intervals(source, info, cache, args.vad_threshold, progress=progress)
    corrected, stats = correct_words(words, speech, duration, args.offset_ms / 1000)
    cuts = silence_cuts(corrected, speech, info["frames"], fps, args.min_silence, args.padding)
    speed = getattr(args, "silence_speed", 0)
    keep_segments(info["frames"], cuts, speed)
    settings = dict(min_silence=args.min_silence, padding=args.padding, silence_speed=speed,
                    vad_threshold=args.vad_threshold, offset_ms=args.offset_ms)
    timeline = dict(version=1, source=info, transcript_sha256=sha256(raw), settings=settings,
                    corrections=stats, cuts=cuts, words=[asdict(w) for w in corrected])
    save_json(path, timeline)
    print(f"{len(corrected):,} words, {len(speech):,} speech intervals. Corrections: {stats}")
    print(f"Saved {path}", flush=True)
    return path


def change_cuts(path: Path, data: dict, ids: list[str], enabled: bool | None) -> None:
    requested = set(ids)
    unknown = requested - {c["id"] for c in data["cuts"]}
    if unknown:
        raise ValueError(f"Unknown cuts: {sorted(unknown)}")
    selected = [cut for cut in data["cuts"] if cut["id"] in requested]
    if enabled is None and not all(is_semantic(c) for c in selected):
        raise ValueError("Only AI speech cuts support automatic thresholds.")
    for cut in selected:
        if is_semantic(cut):
            cut["manual_override"] = enabled
            cut["enabled"] = should_cut(cut, data["semantic"])
        else:
            cut["enabled"] = enabled
    timeline_segments(data)
    save_json(path, data)
    print("Saved the timeline. Run render to refresh video and subtitles.")


def update_semantic(path: Path, data: dict, args: argparse.Namespace) -> None:
    cache_path = path.with_name("decisions.json")
    if cache_path.resolve() == path:
        raise ValueError("Timeline and score cache must be different files.")
    threshold = args.threshold if args.threshold is not None else data.get("semantic", {}).get("threshold", .85)
    check_threshold(threshold)
    original = sha256(path)
    if args.command == "score":
        cache = score_transcript(args.from_json, data, cache_path, args.batch_size, args.refresh,
                                 args.tpm_limit, args.rpm_limit, args.rpd_limit)
    elif "semantic" in data:
        cache = None
        data["semantic"].update(enabled=not args.off, threshold=threshold)
        for cut in data["cuts"]:
            if is_semantic(cut):
                cut["enabled"] = should_cut(cut, data["semantic"])
        timeline_segments(data)
    elif args.off:
        raise ValueError("Score a transcript first.")
    else:
        cache = read_cache(cache_path, data, sentences(data["words"]))
    if cache is not None:
        vad_path = path.with_name("vad.json")
        speech = None
        if vad_path.exists():
            vad = json.loads(vad_path.read_text(encoding="utf-8"))
            if (vad["settings"]["source_sha256"] == data["source"]["sha256"]
                    and vad["settings"]["threshold"] == data["settings"]["vad_threshold"]):
                speech = vad["speech"]
        apply_scores(data, cache, threshold, speech=speech)
    if args.preview:
        print("Preview only. The timeline was left unchanged.")
    else:
        if original != sha256(path):
            raise ValueError("Timeline changed during scoring. Reapply the cached scores with semantic.")
        save_json(path, data)
        print("Updated the timeline. Render to export the new edit.")


def list_cuts(data: dict, args: argparse.Namespace) -> None:
    fps = Fraction(data["source"]["fps"])
    for cut in sorted(data["cuts"], key=lambda c: c["start_frame"]):
        if (args.semantic and not is_semantic(cut)) or (args.active and not cut["enabled"]):
            continue
        if args.review and not (is_semantic(cut) and cut["review"] and cut["manual_override"] is None
                                and cut["probability"] >= data["semantic"]["threshold"]):
            continue
        start = format_srt_time(float(cut["start_frame"] / fps))
        end = format_srt_time(float(cut["end_frame"] / fps))
        state = "cut" if cut["enabled"] else "restored"
        speed = data.get("settings", {}).get("silence_speed")
        if speed and cut["enabled"] and cut["reason"] == "silence":
            state = f"{speed:g}×"
        detail = ""
        if is_semantic(cut):
            if not cut["enabled"] and cut["manual_override"] is not False:
                state = "kept"
            words = data["words"][cut["word_start"]:cut["word_end"]]
            flags = " manual" if cut["manual_override"] is not None else ""
            if cut["review"]:
                flags += f" [{cut['review']}]"
            detail = f"P(cut)={cut['probability']:.4f}{flags} " + " ".join(w["text"] for w in words)
        label = cut["reason"] if cut["enabled"] else cut.get("choice", cut["reason"])
        print(cut["id"], start, end, label, state, detail)


def export(path: Path, data: dict, args: argparse.Namespace) -> None:
    default_dir = path.parent / "semantic" if data.get("semantic", {}).get("enabled") else path.parent
    folder = (args.out_dir or default_dir).resolve()
    words, cues = export_timeline(path, data, folder / "edited.mp4", subtitles_only=args.subtitles_only,
                                  embed_subtitles=args.embed_subtitles, burn_subtitles=args.burn_subtitles,
                                  preset=args.preset, crf=args.crf, subtitle_settings=subtitle_options(args))
    print(f"Exported {words:,} words in {cues:,} cues to {folder}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    play = commands.add_parser("play", help="Open the interactive desktop player without rendering.")
    play.add_argument("timeline", type=Path, nargs="?", help="Reopens the last project by default.")
    analysis = commands.add_parser("analyze", help="Build a reversible timeline from a saved transcript.")
    analysis.add_argument("video", type=Path)
    analysis.add_argument("--from-json", type=Path, required=True)
    analysis.add_argument("--out-dir", type=Path, default=Path("edit"))
    analysis.add_argument("--replace-timeline", action="store_true", help="Discard existing cut overrides.")
    analysis.add_argument("--offset-ms", type=float, default=0, help="Add this offset to all word times.")
    analysis.add_argument("--min-silence", type=float, default=1.2, help="Minimum gap in seconds.")
    analysis.add_argument("--silence-speed", type=float, default=0, help="Speed up pauses 1–32× (0 removes them).")
    analysis.add_argument("--padding", type=float, default=.18, help="Seconds retained on each speech edge.")
    analysis.add_argument("--vad-threshold", type=float, default=.45)
    analysis.add_argument("--render", action="store_true", help="Also export the video and subtitles.")
    render = commands.add_parser("render", help="Apply a timeline to the original video.")
    render.add_argument("timeline", type=Path)
    render.add_argument("--out-dir", type=Path, help="Defaults to the semantic subfolder when active, otherwise beside the timeline.")
    for cmd in (analysis, render):
        cmd.add_argument("--subtitles-only", action="store_true", help="Export both subtitle formats only.")
        cmd.add_argument("--embed-subtitles", action="store_true",
                         help="Render MP4 with a selectable subtitle track and keep the SRT and VTT files.")
        cmd.add_argument("--burn-subtitles", action="store_true",
                         help="Render MP4 with permanent captions drawn on the video frames.")
        cmd.add_argument("--preset", default="veryfast", help="libx264 preset.")
        cmd.add_argument("--crf", type=int, default=19)
        add_subtitle_options(cmd)
    score = commands.add_parser("score", help="Score transcript text with Gemini Decision 2 and cache it.")
    score.add_argument("--from-json", type=Path, required=True)
    score.add_argument("--batch-size", type=int, default=275, help="Questions per request (1 to 1000).")
    score.add_argument("--tpm-limit", type=int, default=DEFAULT_TPM, help="Input tokens per minute (50000 with 5%% held back).")
    score.add_argument("--rpm-limit", type=int, default=DEFAULT_RPM, help="Requests per minute (200).")
    score.add_argument("--rpd-limit", type=int, default=DEFAULT_RPD, help="Requests per Pacific day (10000).")
    score.add_argument("--refresh", action="store_true", help="Request new probabilities even if cached.")
    semantic = commands.add_parser("semantic", help="Reapply cached probabilities offline.")
    for cmd in (score, semantic):
        cmd.add_argument("timeline", type=Path)
        cmd.add_argument("--preview", action="store_true", help="Show the effect without writing the timeline.")
        options = cmd.add_mutually_exclusive_group()
        options.add_argument("--threshold", type=float, help="Minimum P(cut), initially 0.85.")
        if cmd is semantic:
            options.add_argument("--off", action="store_true", help="Disable all AI speech cuts, retaining overrides.")
    for name, help_text in (("list", "Show original cut times."), ("restore", "Disable selected cuts."),
                            ("enable", "Reapply selected cuts."), ("auto", "Clear manual overrides for AI speech cuts.")):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("timeline", type=Path)
        if name == "list":
            cmd.add_argument("--semantic", action="store_true", help="Only show AI speech cut decisions.")
            mode = cmd.add_mutually_exclusive_group()
            mode.add_argument("--active", action="store_true", help="Only show enabled cuts.")
            mode.add_argument("--review", action="store_true", help="Show uncertain timings over threshold.")
        else:
            cmd.add_argument("ids", nargs="+", help="Cut IDs such as cut_0001.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    export_requested = args.command == "render"
    if args.command in ("analyze", "render"):
        video_captions = args.embed_subtitles or args.burn_subtitles
        if args.subtitles_only and video_captions:
            parser.error("--subtitles-only cannot be combined with --embed-subtitles or --burn-subtitles.")
        if args.command == "analyze":
            export_requested = args.render or args.subtitles_only or video_captions
    try:
        if args.command == "play":
            try:
                from lecturecut.ui.player import main as play
            except ImportError as exc:
                raise RuntimeError("Install the optional desktop player with setup_player.ps1.") from exc
            return play(args.timeline)
        path = analyze(args) if args.command == "analyze" else args.timeline.resolve()
        data = load_timeline(path)
        if args.command in ("score", "semantic"):
            update_semantic(path, data, args)
        if args.command in ("restore", "enable", "auto"):
            change_cuts(path, data, args.ids, {"restore": False, "enable": True, "auto": None}[args.command])
        info = data["source"]
        fps = Fraction(info["fps"])
        if args.command == "list":
            list_cuts(data, args)
        if "semantic" in data:
            print(summary(data))
        frames = sum(k.length for k in timeline_segments(data))
        saved = float((info["frames"] - frames) / fps)
        print(f"{sum(c['enabled'] for c in data['cuts'])} active cuts, "
              f"{saved:.3f}s removed, {float(frames / fps):.3f}s retained.", flush=True)
        if export_requested:
            export(path, data, args)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError,
            ZeroDivisionError, ImportError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0

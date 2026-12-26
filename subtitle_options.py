"""Shared command-line controls for the transcriber and offline editor."""

import argparse


def add_subtitle_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("subtitle layout and timing")
    group.add_argument("--include-speakers", action="store_true", help="Prefix cues with speaker labels.")
    group.add_argument("--max-chars", type=int, default=42, help="Characters per line (42).")
    group.add_argument("--max-lines", type=int, default=2, help="Lines per cue (2).")
    group.add_argument("--max-words", type=int, default=14, help="Words per cue (14).")
    group.add_argument("--max-duration", type=float, default=5, help="Maximum cue duration in seconds (5).")
    group.add_argument("--pause-threshold", type=float, default=.6, help="Split on pauses of this many seconds (0.6).")
    group.add_argument("--min-duration", type=float, default=.8, help="Preferred minimum seconds per cue (0.8).")
    group.add_argument("--min-gap", type=float, default=.06, help="Preferred seconds between cues (0.06).")
    group.add_argument("--target-cps", type=float, default=17, help="Target characters per second (17).")
    group.add_argument("--max-cps", type=float, default=20, help="Soft upper reading speed (20).")


def subtitle_options(args: argparse.Namespace) -> dict:
    return dict(include_speakers=args.include_speakers or getattr(args, "diarize", False),
                max_chars_per_line=args.max_chars, max_lines=args.max_lines, max_words=args.max_words,
                max_duration=args.max_duration, pause_threshold=args.pause_threshold,
                min_duration=args.min_duration, min_gap=args.min_gap, target_cps=args.target_cps,
                max_cps=args.max_cps)

"""Sequential project creation. No GUI objects or credentials in queue entries."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from lecturecut.editing.timeline import load_timeline
from lecturecut.gemini.decision_limits import QuotaExhausted
from lecturecut.gemini.gemini_keys import safe_error
from lecturecut.media import sha256
from lecturecut.pipeline import VideoSettings, process_video, suggested_folder


@dataclass
class BatchItem:
    settings: VideoSettings
    pdfs: tuple[Path, ...] = ()
    result: Path | None = field(default=None, init=False)
    detail: str = field(default="", init=False)
    _slide_digest: str = field(default="", init=False)
    _transcript_saved: bool = field(default=False, init=False)

    @property
    def action(self):
        if self.pdfs:
            return "Match + transcribe" if self.settings.transcript_only else "Match slides"
        return "Transcribe" if self.settings.transcript_only else "Edit video"

    @property
    def cloud_inputs(self):
        s = self.settings
        if self.pdfs and (not s.transcript_only or self._transcript_saved):
            return ()
        inputs = []
        if not s.raw:
            inputs.append("audio")
        if not s.transcript_only and s.semantic and not s.scores:
            inputs.append("transcript text")
        return tuple(inputs)

    def process(self, report, api_key):
        if self.cloud_inputs and not api_key:
            raise ValueError("Configure a Gemini API key to process this recording.")
        if not self.pdfs:
            return process_video(self.settings, report, api_key=api_key)
        return self._match_slides(report, api_key)

    def _match_slides(self, report, api_key):
        from lecturecut.slides.slide_match import scan
        from lecturecut.slides.slides import SlideTrack, create_project

        s = self.settings
        path = s.folder / "project.json"
        report(0, "Checking video and PDFs")
        if not self._slide_digest:
            create_project(s.video, self.pdfs, s.folder)
            self._slide_digest = sha256(path)
        elif self._slide_digest != sha256(path):
            raise ValueError("The slide project changed. Open it to continue.")
        data = load_timeline(path)

        # The shared pipeline scans unassigned slides while transcribing.
        if s.transcript_only and data["stage"] == "slides":
            def transcription_progress(percent, message):
                # The final callback follows the atomic project replacement.
                # Record its new digest before accepting a stop at this boundary.
                if percent < 100:
                    report(percent * 90 // 100, message)

            warnings = []
            process_video(replace(s, slide_project_digest=self._slide_digest),
                          transcription_progress, api_key=api_key, warning=warnings.append)
            self._slide_digest = sha256(path)
            self._transcript_saved = True
            data = load_timeline(path)
            if warnings:
                raise RuntimeError("Transcript saved. Retry to repeat only slide matching.\n" + "\n".join(warnings))
            report(90, "Transcript saved")

        # Read the saved alignment after the worker finishes. A retry of a failed
        # scan or transcript match is now entirely local.
        slides = SlideTrack(path, data["source"])
        if not slides.alignment.scanned:
            end = 90 if s.transcript_only else 99
            result = scan(s.video, data["source"]["video_stream"], slides,
                          lambda p, msg: report(p * end // 100, msg))
            slides.change(result)
        if not any(v.page for v in slides.alignment.visits):
            self.detail = "No slides identified. Open the project to adjust the area or mark slides."
        elif s.transcript_only:
            from lecturecut.slides.explanation_match import match
            from lecturecut.slides.explanations import ExplanationTrack

            track = ExplanationTrack(slides, data["words"])
            track.accept(match(track, lambda p, msg: report(90 + p * 9 // 100, msg)))
        report(100, "Slide project ready")
        return path


def plan_items(videos, settings, *, pdfs=(), reserved=()):
    """Expand one setup into separate projects, including same-stem recordings."""
    if len(videos) > 1 and (settings.raw or settings.scores):
        raise ValueError("Add recordings with saved transcripts or scores one at a time.")
    taken = set(reserved)
    items = []
    for video in videos:
        video = Path(video).resolve()
        folder = settings.folder if len(videos) == 1 else suggested_folder(video, taken)
        if folder in taken:
            raise ValueError(f"Another queued project uses {folder}. Choose a different folder.")
        # One recording can be used by several rows or by an already open project.
        item = BatchItem(replace(settings, video=video, folder=folder, move_video=False), tuple(pdfs))
        item.settings.validate()
        items.append(item)
        taken.add(folder)
    return items


def run_batch(items, progress, finished, cancelled, *, api_key=None):
    """Run unfinished items in order. A bad input must not block other recordings."""
    exhausted = None
    for index, item in enumerate(items):
        if cancelled():
            return
        if item.result:
            continue
        if exhausted and item.cloud_inputs:
            item.detail = exhausted
            finished(index, "Skipped")
            continue
        item.detail = ""

        def report(percent, message):
            if percent < 100 and cancelled():
                raise InterruptedError()
            progress(index, percent, message)

        try:
            item.result = item.process(report, api_key if item.cloud_inputs else None)
        except InterruptedError:
            finished(index, "Stopped")
            return
        except Exception as exc:
            item.detail = safe_error(exc, api_key)
            if isinstance(exc, QuotaExhausted):
                exhausted = item.detail
            finished(index, "Failed")
        else:
            finished(index, "Review" if item.detail else "Done")

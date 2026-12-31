"""New video workflow with local media and no calls to Google."""

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from lecturecut.media import decode_pcm, probe, save_json, sha256
from lecturecut.pipeline import VideoSettings, process_video, suggested_folder
from lecturecut.editing.timeline import load_timeline


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        quota = patch("lecturecut.gemini.decision_limits.TRANSCRIBE_DB", self.root / "transcription.sqlite3")
        quota.start()
        self.addCleanup(quota.stop)
        self.video = self.root / "Talk 1.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=128x72:r=5",
                        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "62",
                        "-c:v", "libx264", "-c:a", "aac", str(self.video)], check=True)
        self.folder = suggested_folder(self.video)
        self.options = VideoSettings(self.video, self.folder, chunk_minutes=1, semantic=False)
        self.raw = self.root / "raw.json"
        save_json(self.raw, dict(words=[dict(text="First.", start=.1, end=1.),
                                        dict(text="Last.", start=60.1, end=61.)]))
        self.ticks = []
        vad = patch("lecturecut.editing.edit.speech_intervals", return_value=[[0, 1], [60, 61]])
        vad.start()
        self.addCleanup(vad.stop)

    def report(self, percent, stage):
        self.ticks.append(percent)

    def test_default_project_moves_video_without_rendering(self):
        from lecturecut.editing.preview import ReviewSession
        self.assertEqual(self.folder.name, "Talk 1_LectureCut")
        digest = sha256(self.video)
        path = process_video(replace(self.options, raw=self.raw), self.report)
        self.assertFalse(self.video.exists())
        self.assertEqual(ReviewSession(path).source, self.folder / self.video.name)
        self.assertEqual(sha256(self.folder / self.video.name), digest)
        self.assertEqual(load_timeline(path)["source"]["path"], self.video.name)
        self.assertFalse((self.folder / "edited.mp4").exists())
        self.assertTrue((self.folder / "edited.vtt").exists())
        self.assertEqual(suggested_folder(self.video).name, "Talk 1_LectureCut (2)")

    def test_cross_drive_move_reserves_export_name(self):
        from lecturecut.editing.preview import ReviewSession
        video = self.video.rename(self.root / "edited.mp4")
        digest = sha256(video)
        with patch("lecturecut.pipeline.os.link", side_effect=OSError("different drives")):
            path = process_video(replace(self.options, video=video, raw=self.raw), self.report)
        self.assertFalse(video.exists())
        self.assertEqual(ReviewSession(path).source.name, "edited (original).mp4")
        self.assertEqual(sha256(ReviewSession(path).source), digest)

    def test_failed_move_keeps_original_playable(self):
        from lecturecut.editing.preview import ReviewSession
        warnings = []
        with patch("lecturecut.pipeline.os.link", side_effect=OSError("different drives")), \
                patch("lecturecut.pipeline._copy_video", side_effect=OSError("full disk")):
            path = process_video(replace(self.options, raw=self.raw), self.report, warning=warnings.append)
        self.assertEqual(ReviewSession(path).source, self.video)
        self.assertIn("full disk", warnings[0])
        self.assertFalse((self.folder / self.video.name).exists())

    def test_add_transcription_to_existing_slide_project(self):
        from lecturecut.media import video_info
        from lecturecut.editing.preview import ReviewSession
        self.folder.mkdir()
        project = self.folder / "project.json"
        info = dict(video_info(self.video), path=str(self.video))
        save_json(project, dict(version=1, stage="slides", source=info, cuts=[], words=[]))
        opts = replace(self.options, transcript_only=True, move_video=False,
                       slide_project_digest=sha256(project))
        with patch("lecturecut.pipeline._transcribe", side_effect=lambda *a: shutil.copyfile(self.raw, a[2])) as upload:
            with self.assertRaisesRegex(ValueError, "changed"):
                process_video(replace(opts, slide_project_digest="stale"), self.report, api_key="test")
            text = self.folder / "transcript.txt"
            text.write_text("existing", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "already has transcript"):
                process_video(opts, self.report, api_key="test")
            self.assertEqual(text.read_text(encoding="utf-8"), "existing")
            text.unlink()
            upload.assert_not_called()
            self.assertEqual(process_video(opts, self.report, api_key="test"), project)
            upload.assert_called_once()
            session = ReviewSession(project)
            self.assertEqual(session.data["stage"], "transcript")
            self.assertEqual(session.source, self.video)

    def test_transcribe_then_upgrade_without_second_upload(self):
        from lecturecut.editing.preview import ReviewSession
        opts = replace(self.options, transcript_only=True, semantic=True)
        with patch("lecturecut.pipeline._transcribe", side_effect=lambda *a: shutil.copyfile(self.raw, a[2])) as upload, \
                patch("lecturecut.pipeline.score_transcript", side_effect=AssertionError("unexpected scoring")), \
                patch("lecturecut.editing.edit.speech_intervals", side_effect=AssertionError("unexpected VAD")):
            path = process_video(opts, self.report, api_key="test")
            upload.assert_called_once()
        self.assertEqual(path.name, "project.json")
        self.assertEqual(ReviewSession(path).data["stage"], "transcript")
        self.assertFalse((self.folder / "timeline.json").exists())
        text = self.folder / "transcript.txt"
        self.assertEqual(text.read_text(encoding="utf-8"), "First.\n\nLast.\n")
        for ext in ("srt", "vtt"):
            cues = (self.folder / f"transcript.{ext}").read_text(encoding="utf-8")
            self.assertIn("Last.", cues)
            self.assertIn("00:01:00", cues)
        self.assertEqual(sorted(self.ticks), self.ticks)
        raw = self.folder / "raw.json"
        upgrade = replace(self.options, video=ReviewSession(path).source, upgrade=True, raw=raw)
        with patch("lecturecut.pipeline._transcribe", side_effect=AssertionError("second upload")), \
                patch("lecturecut.pipeline.configured_key", side_effect=AssertionError("offline")):
            with patch("lecturecut.pipeline._score_and_export", side_effect=InterruptedError), self.assertRaises(InterruptedError):
                process_video(upgrade, self.report)
            self.assertEqual(ReviewSession(path).data["stage"], "transcript")
            timeline = process_video(upgrade, self.report)
        self.assertEqual(ReviewSession(path).path, timeline)
        self.assertEqual(sha256(raw), sha256(self.raw))
        self.assertTrue(load_timeline(timeline)["cuts"])
        self.assertTrue((self.folder / "edited.srt").exists())
        self.assertEqual(ReviewSession(timeline).source, self.folder / self.video.name)
        self.assertEqual(text.read_text(encoding="utf-8"), "First.\n\nLast.\n")

    def test_audio_transcript_and_changed_raw_guard(self):
        from lecturecut.editing.preview import ReviewSession
        audio = self.root / "audio.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.video), "-vn", str(audio)], check=True)
        path = process_video(replace(self.options, video=audio, raw=self.raw, transcript_only=True), self.report)
        self.assertIsNone(ReviewSession(path).data["source"]["video_stream"])
        self.assertTrue(audio.exists())
        raw = self.folder / "raw.json"
        save_json(raw, {})
        upgrade = replace(self.options, upgrade=True, raw=raw, render=False)
        with self.assertRaisesRegex(ValueError, "transcript has changed"):
            process_video(upgrade, self.report)
        shutil.copyfile(self.raw, raw)
        self.assertTrue(process_video(upgrade, self.report).is_file())

    @unittest.skipUnless(importlib.util.find_spec("PySide6") and importlib.util.find_spec("mpv"), "Desktop")
    def test_audio_transcript_playback(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from lecturecut.ui.player import Player
        app = QApplication.instance() or QApplication([])
        audio = self.root / "lecture.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.video), "-vn", str(audio)], check=True)
        path = process_video(replace(self.options, video=audio, raw=self.raw, transcript_only=True), self.report)
        try:
            ui = Player(path, mpv_options={"vo": "null", "ao": "null"})
        except (OSError, ImportError) as exc:
            self.skipTest(f"libmpv unavailable: {exc}")
        try:
            ui.show()
            ui.seek(.4)
            for _ in range(100):
                QTest.qWait(30)
                if ui._loading is None:
                    break
            self.assertIsNone(ui._loading)
            self.assertTrue(ui.audio_caption.isVisible())
            self.assertEqual(ui.audio_caption.text(), "First.")
            self.assertAlmostEqual(ui.position, .4, delta=.1)
        finally:
            ui.close()
            app.processEvents()

    @unittest.skipUnless(importlib.util.find_spec("PySide6") and importlib.util.find_spec("mpv"), "Desktop")
    def test_transcript_player_and_upgrade_dialog(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
        from PySide6.QtCore import QTimer
        from lecturecut.ui.new_video import NewVideoDialog, ProjectDialog
        from lecturecut.ui.player import Player
        app = QApplication.instance() or QApplication([])
        chooser = ProjectDialog(video=self.video)
        cards = chooser.findChildren(QPushButton, "workflow")
        self.assertEqual([c.accessibleName() for c in cards], ["Edit video", "Transcribe", "Match slides"])
        with patch("lecturecut.ui.slide_setup.NewSlidesDialog.exec", return_value=0) as slides:
            cards[2].click()
            slides.assert_called_once()
        with patch("lecturecut.ui.new_video.NewVideoDialog.exec", return_value=0):
            cards[1].click()
        d = NewVideoDialog(video=self.video, transcript_only=True)
        d.transcript.setCurrentIndex(1)
        d.raw.setText(str(self.raw))
        self.assertFalse(d.tabs.isTabVisible(1))
        self.assertTrue(d.render.isHidden())
        path = process_video(d.settings(), self.report)
        try:
            ui = Player(path, mpv_options={"vo": "null", "ao": "null"})
        except (OSError, ImportError) as exc:
            self.skipTest(f"libmpv unavailable: {exc}")
        try:
            ui.show()
            app.processEvents()
            self.assertTrue(ui.create_btn.isVisible())
            self.assertTrue(ui.panel.isHidden())
            ui.search.setText("Last")
            self.assertEqual(ui.rows.rowCount(), 1)
            with patch.object(QApplication, "clipboard") as clipboard:
                ui.copy_btn.click()
                clipboard.return_value.setText.assert_called_once_with("First.\n\nLast.")
            def start_upgrade():
                dialog = app.activeModalWidget()
                self.assertIsInstance(dialog, NewVideoDialog)
                self.assertFalse(dialog.tabs.isTabVisible(0))
                self.assertEqual(dialog.settings().raw, path.parent / "raw.json")
                self.assertFalse(dialog.render.isChecked())
                dialog.start.click()
            QTimer.singleShot(0, start_upgrade)
            with patch.object(QMessageBox, "warning", side_effect=lambda *a: app.activeModalWidget().reject()) as warn, \
                    patch("lecturecut.pipeline._transcribe", side_effect=AssertionError("duplicate upload")):
                ui.create_btn.click()
                warn.assert_not_called()
            self.assertTrue(ui.panel.isVisible())
            self.assertTrue(ui.create_btn.isHidden())
            self.assertEqual(ui.full_text(), "First.\n\nLast.")
            self.assertTrue(ui.open_project(path))
            self.assertFalse(ui.transcript_only)
        finally:
            ui.close()
            app.processEvents()

    def test_local_work_overlaps_cloud_stages_and_is_reused(self):
        detecting, decoding = Event(), Event()
        speech = [[0, 1], [60, 61]]
        paths = []

        def detect(source, info, cache, threshold, *, progress):
            progress(42)
            detecting.set()
            save_json(cache, dict(speech=speech))
            return speech

        def transcribe(settings, info, raw, report, key):
            self.assertTrue(detecting.wait(5))
            shutil.copyfile(self.raw, raw)

        def prepare(source, stream, rate, channels, target, **kwargs):
            paths.append(target)
            decoding.set()
            decode_pcm(source, stream, rate, channels, target, **kwargs)

        def score(*args, **kwargs):
            self.assertTrue(decoding.wait(5))
            kwargs["progress"](2, 2)
            return {}

        with patch("lecturecut.editing.edit.speech_intervals", side_effect=detect) as vad, \
                patch("lecturecut.pipeline._transcribe", side_effect=transcribe), \
                patch("lecturecut.pipeline.decode_pcm", side_effect=prepare), \
                patch("lecturecut.pipeline.score_transcript", side_effect=score), \
                patch("lecturecut.pipeline.apply_scores"), \
                patch("lecturecut.editing.render.decode_pcm", side_effect=AssertionError("duplicate decode")):
            process_video(replace(self.options, semantic=True, render=True), self.report, api_key="test")
        vad.assert_called_once()
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].parent.exists())
        self.assertTrue((self.folder / "edited.mp4").exists())
        self.assertEqual(sorted(self.ticks), self.ticks)

    def test_cancel_during_score_wait_cleans_up_audio(self):
        started, cancelled = Event(), Event()
        messages = []

        def prepare(*args, on_update):
            on_update(31_000_000)
            started.set()
            self.assertTrue(cancelled.wait(5))
            on_update(62_000_000)

        def score(*args, **kwargs):
            self.assertTrue(started.wait(5))
            kwargs["wait"](65)

        def cancel(percent, message):
            if "Waiting for Gemini" in message:
                messages.append(message)
                cancelled.set()
                raise InterruptedError()

        with patch("lecturecut.pipeline.decode_pcm", side_effect=prepare), \
                patch("lecturecut.pipeline.score_transcript", side_effect=score), \
                self.assertRaises(InterruptedError):
            process_video(replace(self.options, raw=self.raw, semantic=True, render=True), cancel, api_key="test")
        self.assertIn("rate limit to reset", messages[0])
        self.assertTrue(self.video.exists())
        self.assertIn("Preparing export audio 50%", messages[0])
        self.assertFalse(any(p.is_dir() for p in self.folder.iterdir()))

    def test_failed_audio_preparation_stops_before_more_paid_scoring(self):
        from concurrent.futures import Future

        failed = Future()
        failed.set_exception(OSError("No space for audio"))
        with patch("lecturecut.pipeline.ThreadPoolExecutor") as pool, \
                patch("lecturecut.gemini.decisions.request_batch") as send:
            pool.return_value.__enter__.return_value.submit.return_value = failed
            opts = replace(self.options, raw=self.raw, render=True, semantic=True)
            with self.assertRaisesRegex(OSError, "No space for audio"):
                process_video(opts, self.report, api_key="test")
            send.assert_not_called()
        self.assertTrue((self.folder / "timeline.json").is_file())
        self.assertFalse((self.folder / "edited.mp4").exists())

    def test_short_video_cli_uploads_only_audio_and_cleans_up_on_failure(self):
        from lecturecut.gemini.transcribe import transcribe_with_chunking

        uploads = []

        def upload(file, config):
            uploads.append(Path(file))
            self.assertEqual(config["mime_type"], "audio/flac")
            self.assertEqual([s["codec_type"] for s in probe(file)["streams"]], ["audio"])
            return SimpleNamespace(name="temporary", state="FAILED")

        with patch.dict(os.environ, GEMINI_API_KEY="test-only"), patch("google.genai.Client") as sdk:
            api = sdk.return_value
            api.files.upload.side_effect = upload
            with self.assertRaisesRegex(RuntimeError, "processing failed"):
                transcribe_with_chunking(self.video)
            api.files.delete.assert_called_once_with(name="temporary")
        self.assertEqual(len(uploads), 1)
        self.assertFalse(uploads[0].exists())
        self.assertTrue(self.video.exists())

    def test_import_offline_export_and_protect_existing_edit(self):
        settings = replace(self.options, raw=self.raw, max_chars=35, render=True, move_video=False)
        with patch("google.genai.Client", side_effect=AssertionError("unexpected network")):
            path = process_video(settings, self.report)
        self.assertEqual(self.ticks[-1], 100)
        self.assertEqual(sorted(self.ticks), self.ticks)
        data = load_timeline(path)
        self.assertEqual(data["output"]["max_chars_per_line"], 35)
        self.assertEqual(sha256(self.raw), sha256(self.folder / "raw.json"))
        for ext in (".srt", ".vtt"):
            text = (self.folder / ("edited" + ext)).read_text(encoding="utf-8")
            self.assertIn("Last.", text)
            self.assertNotIn("00:01:00", text)
        self.assertLess(float(probe(self.folder / "edited.mp4")["format"]["duration"]), 5.)
        digest = sha256(path)
        self.assertNotEqual(suggested_folder(self.video), self.folder)
        with self.assertRaisesRegex(ValueError, "empty project"):
            process_video(settings, self.report)
        self.assertEqual(sha256(path), digest)

    def test_resume_background_chunk_without_duplicate_upload(self):
        from lecturecut.gemini.transcribe import get_media_duration

        lengths = []

        def upload(file, config):
            lengths.append(get_media_duration(Path(file)))
            self.assertEqual(config["mime_type"], "audio/flac")
            return SimpleNamespace(name="audio", state="ACTIVE", uri="mock", mime_type="audio/flac")

        def received(key):
            return SimpleNamespace(status="completed", words=[dict(text=key+".", start=.1, end=1.)])

        def stop(percent, message):
            if "2/2" in message and "Submitted" in message:
                raise InterruptedError()

        key = "test-dummy-session-value"
        with patch.dict(os.environ, GEMINI_API_KEY="other"), patch("google.genai.Client") as sdk:
            api = sdk.return_value
            api.files.upload.side_effect = upload
            api.interactions.create.side_effect = [SimpleNamespace(id="First"), SimpleNamespace(id="Last")]
            api.interactions.get.side_effect = received
            options = replace(self.options, render=False)
            with self.assertRaises(InterruptedError):
                process_video(options, stop, api_key=key)
            self.assertFalse((self.folder / "raw.json").exists())
            self.assertTrue(all(key.encode() not in f.read_bytes() for f in self.folder.iterdir()))
            with self.assertRaisesRegex(ValueError, "different settings"):
                process_video(replace(options, language="fr"), self.report)
            path = process_video(options, self.report, api_key=key)
            self.assertEqual(os.getenv("GEMINI_API_KEY"), "other")
            self.assertTrue(all(call.kwargs["api_key"] == key for call in sdk.call_args_list))
            self.assertEqual(api.files.upload.call_count, 2)
            self.assertEqual(api.interactions.create.call_count, 2)
            self.assertEqual(api.interactions.get.call_count, 2)
        self.assertEqual(len(lengths), 2)
        self.assertAlmostEqual(lengths[0], 60.)
        self.assertAlmostEqual(lengths[1], 2., delta=.1)
        raw = json.loads((self.folder / "raw.json").read_text())
        self.assertEqual([c["offset_seconds"] for c in raw["chunks"]], [0., 60.])
        self.assertFalse((self.folder / "edited.mp4").exists())
        self.assertTrue((self.folder / "edited.vtt").exists())
        self.assertEqual(load_timeline(path)["words"][1]["text"], "Last.")
        self.assertFalse((self.folder / "transcription.partial.json").exists())
        self.assertTrue(all(key.encode() not in f.read_bytes() for f in self.folder.iterdir()))

    def test_busy_upload_submit_poll_and_failed_background_interaction(self):
        opts = replace(self.options, transcript_only=True, chunk_minutes=5, move_video=False)
        busy = RuntimeError("Busy")
        busy.status_code = 503
        limited = RuntimeError("Check your plan and billing details. RequestsPerMinutePerProject")
        limited.status_code = 429
        limited.response = SimpleNamespace(headers={"Retry-After": "150"})
        upload = SimpleNamespace(name="audio", state="ACTIVE", uri="mock", mime_type="audio/flac")
        now = 1000.
        waits = []

        def wait(seconds, report, *args):
            nonlocal now
            waits.append(seconds)
            now += seconds

        with patch("google.genai.Client") as sdk, patch("lecturecut.pipeline._wait", side_effect=wait), \
                patch("lecturecut.gemini.decision_limits.time.time", side_effect=lambda: now):
            api = sdk.return_value
            api.files.upload.side_effect = [busy, upload]
            api.interactions.create.side_effect = [limited, SimpleNamespace(id="first"), SimpleNamespace(id="next")]
            api.interactions.get.side_effect = [
                busy, SimpleNamespace(status="failed", errors=[{"code": "service_unavailable"}]),
                SimpleNamespace(status="completed", words=[dict(text="Done.", start=.1, end=1.)]),
            ]
            path = process_video(opts, self.report, api_key="fake")
            self.assertEqual(sdk.call_args.kwargs["http_options"]["retry_options"]["attempts"], 1)
            self.assertEqual(waits, [120, 150, 120, 120])
            self.assertEqual([call.args[0] for call in api.interactions.get.call_args_list],
                             ["first", "first", "next"])
            self.assertEqual(api.files.upload.call_count, 2)  # One busy upload, then one reusable file.
            api.files.delete.assert_called_once_with(name="audio")
            self.assertEqual(load_timeline(path)["words"][0]["text"], "Done.")

    def test_busy_second_chunk_resumes_without_repeating_the_first(self):
        from lecturecut.gemini.decision_limits import MAX_ATTEMPTS

        opts = replace(self.options, transcript_only=True, move_video=False)
        busy = SimpleNamespace(status="failed", errors=[{
            "code": "UNAVAILABLE", "message": "The model is currently experiencing high demand. Please try again later."
        }])
        first = SimpleNamespace(status="completed", words=[dict(text="First.", start=.1, end=1.)])
        last = SimpleNamespace(status="completed", words=[dict(text="Last.", start=.1, end=1.)])
        now = 1000.
        waits = []

        def wait(seconds, report, *args):
            nonlocal now
            waits.append(seconds)
            now += seconds

        with patch("google.genai.Client") as sdk, patch("lecturecut.pipeline._wait", side_effect=wait), \
                patch("lecturecut.gemini.decision_limits.time.time", side_effect=lambda: now):
            api = sdk.return_value
            api.files.upload.return_value = SimpleNamespace(name="audio", state="ACTIVE", uri="mock", mime_type="audio/flac")
            api.interactions.create.side_effect = [SimpleNamespace(id=str(i)) for i in range(MAX_ATTEMPTS + 2)]
            api.interactions.get.side_effect = [first] + [busy] * MAX_ATTEMPTS + [last]
            with self.assertRaisesRegex(RuntimeError, r"2/2.*6 attempts"):
                process_video(opts, self.report, api_key="fake")
            state = json.loads((self.folder / "transcription.partial.json").read_text())
            self.assertNotIn("pending", state)
            self.assertEqual(len(state["chunks"]), 1)
            self.assertEqual(api.files.upload.call_count, 2)
            self.assertEqual(api.files.delete.call_count, 2)
            self.assertEqual(api.interactions.create.call_count, 1 + MAX_ATTEMPTS)
            self.assertEqual(waits, [120] * (MAX_ATTEMPTS - 1))
            self.ticks.clear()
            path = process_video(opts, self.report, api_key="fake")
            self.assertEqual(waits, [120] * MAX_ATTEMPTS)
            self.assertEqual(api.files.upload.call_count, 3)
            self.assertTrue(all(call.kwargs["model"] == "gemini-transcribe-1"
                                for call in api.interactions.create.call_args_list))
            self.assertEqual([word["text"] for word in load_timeline(path)["words"]], ["First.", "Last."])

    def test_busy_submissions_and_failed_jobs_share_one_attempt_limit(self):
        from lecturecut.gemini.decision_limits import MAX_ATTEMPTS, QuotaExhausted, TranscriptionBudget
        from lecturecut.gemini.transcribe import transcribe_audio

        now = 1000.

        def wait(seconds):
            nonlocal now
            now += seconds

        audio = self.root / "sample.flac"
        audio.touch()
        budget = TranscriptionBudget(api_key="test", rpd=MAX_ATTEMPTS, wait=wait)
        with patch("google.genai.Client") as sdk, patch("lecturecut.gemini.decision_limits.time.time", side_effect=lambda: now):
            api = sdk.return_value
            api.files.upload.return_value = SimpleNamespace(name="audio", state="ACTIVE", uri="mock", mime_type="audio/flac")
            api.interactions.create.side_effect = [RuntimeError("503 UNAVAILABLE"), SimpleNamespace(id="job")] * MAX_ATTEMPTS
            api.interactions.get.return_value = SimpleNamespace(status="failed", errors=[{"code": "UNAVAILABLE"}])
            with self.assertRaisesRegex(RuntimeError, "6 attempts"):
                transcribe_audio(audio, api_key="test", duration=62, fallback_model=None, budget=budget)
            self.assertEqual(api.interactions.create.call_count, MAX_ATTEMPTS)
            self.assertEqual(now, 1000 + (MAX_ATTEMPTS - 1) * 120)
            api.files.upload.assert_called_once()
            api.files.delete.assert_called_once()
            with self.assertRaises(QuotaExhausted):
                budget.reserve(1)

    def test_exhausted_poll_retries_never_submit_to_a_fallback_model(self):
        from lecturecut.gemini.decision_limits import MAX_ATTEMPTS
        from lecturecut.gemini.transcribe import PendingInteraction, transcribe_audio

        audio = self.root / "sample.flac"
        audio.touch()
        waits = []
        with patch("google.genai.Client") as sdk:
            api = sdk.return_value
            api.files.upload.return_value = SimpleNamespace(name="audio", state="ACTIVE", uri="mock", mime_type="audio/flac")
            api.interactions.create.return_value = SimpleNamespace(id="accepted")
            api.interactions.get.side_effect = RuntimeError("503 UNAVAILABLE")
            with self.assertRaisesRegex(PendingInteraction, "6 attempts"):
                transcribe_audio(audio, api_key="fake", duration=62, wait=waits.append)
            self.assertEqual(waits, [120] * (MAX_ATTEMPTS - 1))
            api.interactions.create.assert_called_once()
            self.assertEqual([call.args[0] for call in api.interactions.get.call_args_list], ["accepted"] * MAX_ATTEMPTS)
            api.close.assert_called_once()

    def test_stop_during_poll_backoff_preserves_id_and_resumes_without_upload(self):
        opts = replace(self.options, transcript_only=True, chunk_minutes=5, move_video=False)
        def stop(percent, message):
            if "Gemini busy" in message:
                self.assertIn("120s", message)
                raise InterruptedError()

        with patch("google.genai.Client") as sdk:
            api = sdk.return_value
            api.files.upload.return_value = SimpleNamespace(name="f", state="ACTIVE", uri="mock", mime_type="audio/flac")
            api.interactions.create.return_value = SimpleNamespace(id="accepted")
            api.interactions.get.side_effect = [
                RuntimeError("503 UNAVAILABLE"),
                SimpleNamespace(status="completed", words=[dict(text="Done.", start=.1, end=1.)]),
            ]
            with self.assertRaises(InterruptedError):
                process_video(opts, stop, api_key="fake")
            state = json.loads((self.folder / "transcription.partial.json").read_text())
            self.assertEqual(state["pending"], "accepted")
            with patch("lecturecut.pipeline._wait") as wait:
                path = process_video(opts, self.report, api_key="fake")
                wait.assert_called_once()
                self.assertTrue(0 < wait.call_args.args[0] <= 120)
            api.files.upload.assert_called_once()
            api.interactions.create.assert_called_once()
            self.assertEqual(load_timeline(path)["stage"], "transcript")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "Optional desktop player")
    def test_process_from_dialog(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox
        from lecturecut.ui.new_video import NewVideoDialog
        app = QApplication.instance() or QApplication([])
        d = NewVideoDialog(video=self.video)
        self.assertEqual(Path(d.folder.text()), self.folder)
        d.speakers.setChecked(True)
        self.assertEqual(d.chunk.maximum(), 15)
        d.transcript.setCurrentIndex(1)
        d.raw.setText(str(self.raw))
        d.semantic.setCurrentIndex(2)
        self.assertIn("Offline", d.notice.text())
        self.assertFalse(d.render.isChecked())
        self.assertTrue(d.advanced.isHidden())
        d.render.setChecked(True)
        self.assertFalse(d.advanced.isHidden())
        self.assertTrue(d.advanced.options.isHidden())
        self.assertEqual(d.advanced.values(), dict(preset="veryfast", crf=19,
                                                   embed_subtitles=False, burn_subtitles=False))
        d.advanced.burn_subtitles.click()
        self.assertTrue(d.settings().burn_subtitles)
        self.assertFalse(d.settings().embed_subtitles)
        self.assertTrue(d.advanced.both_notice.isHidden())
        d.advanced.embed_subtitles.click()
        self.assertTrue(d.settings().embed_subtitles)
        self.assertFalse(d.advanced.both_notice.isHidden())
        d.advanced.toggle.click()
        self.assertFalse(d.advanced.options.isHidden())
        d.advanced.crf.setValue(22)
        self.assertEqual(d.settings().crf, 22)
        d.render.setChecked(False)
        self.assertEqual(d.settings().crf, 19)
        self.assertFalse(d.settings().embed_subtitles)
        self.assertFalse(d.settings().burn_subtitles)
        self.assertTrue(d.move_video.isChecked())
        d.characters.setValue(39)
        timer = QTimer(d, singleShot=True, interval=20000)
        timer.timeout.connect(d.reject)
        timer.start()
        with patch.object(QMessageBox, "warning", side_effect=lambda *args: d.reject()) as warning:
            QTimer.singleShot(0, d.start.click)
            accepted = d.exec()
            warning.assert_not_called()
        timer.stop()
        self.assertTrue(accepted)
        self.assertEqual(d.bar.value(), 100)
        self.assertEqual(load_timeline(d.timeline)["output"]["max_chars_per_line"], 39)
        app.processEvents()

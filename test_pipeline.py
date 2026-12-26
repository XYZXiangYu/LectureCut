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

from media import decode_pcm, probe, save_json, sha256
from pipeline import VideoSettings, process_video, suggested_folder
from timeline import load_timeline


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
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
        vad = patch("edit.speech_intervals", return_value=[[0, 1], [60, 61]])
        vad.start()
        self.addCleanup(vad.stop)

    def report(self, percent, stage):
        self.ticks.append(percent)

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

        with patch("edit.speech_intervals", side_effect=detect) as vad, \
                patch("pipeline._transcribe", side_effect=transcribe), \
                patch("pipeline.decode_pcm", side_effect=prepare), \
                patch("pipeline.score_transcript", side_effect=score), \
                patch("pipeline.apply_scores"), \
                patch("render.decode_pcm", side_effect=AssertionError("duplicate decode")):
            process_video(replace(self.options, semantic=True), self.report, api_key="test")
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

        with patch("pipeline.decode_pcm", side_effect=prepare), \
                patch("pipeline.score_transcript", side_effect=score), \
                self.assertRaises(InterruptedError):
            process_video(replace(self.options, raw=self.raw, semantic=True), cancel, api_key="test")
        self.assertIn("rate limit to reset", messages[0])
        self.assertIn("Preparing export audio 50%", messages[0])
        self.assertFalse(any(p.is_dir() for p in self.folder.iterdir()))

    def test_short_video_cli_uploads_only_audio_and_cleans_up_on_failure(self):
        from transcribe import transcribe_with_chunking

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
        settings = replace(self.options, raw=self.raw, max_chars=35)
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
        from transcribe import get_media_duration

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

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "Optional desktop player")
    def test_process_from_dialog(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox
        from new_video import NewVideoDialog
        app = QApplication.instance() or QApplication([])
        d = NewVideoDialog(video=self.video)
        self.assertEqual(Path(d.folder.text()), self.folder)
        d.speakers.setChecked(True)
        self.assertEqual(d.chunk.maximum(), 15)
        d.transcript.setCurrentIndex(1)
        d.raw.setText(str(self.raw))
        d.semantic.setCurrentIndex(2)
        self.assertIn("Offline", d.notice.text())
        d.render.setChecked(False)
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

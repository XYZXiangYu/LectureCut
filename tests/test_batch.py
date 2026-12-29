"""Batch setup, ordering and recovery. No credentials or external requests."""

import importlib.util
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from lecturecut.batch import BatchItem, plan_items, run_batch
from lecturecut.gemini.decision_limits import QuotaExhausted
from lecturecut.pipeline import VideoSettings


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.videos = [root / name for name in ("Talk.mp4", "Talk.mkv", "Other.mp4")]
        for path in self.videos:
            path.touch()
        self.settings = VideoSettings(self.videos[0], root / "Project", semantic=False)
        self.pdf = root / "Slides.pdf"
        self.pdf.touch()
        self.key = "fake-test-key-never-log-this"
        ffmpeg = patch("lecturecut.pipeline.shutil.which", return_value="ffmpeg")
        ffmpeg.start()
        self.addCleanup(ffmpeg.stop)

    def test_reserved_names_same_stem_and_saved_material(self):
        base = self.settings.folder.parent / "Talk_LectureCut"
        base.mkdir()
        items = plan_items(self.videos, self.settings, reserved=[base.with_name(base.name + " (2)")])
        self.assertEqual([i.settings.folder.name for i in items],
                         ["Talk_LectureCut (3)", "Talk_LectureCut (4)", "Other_LectureCut"])
        self.assertTrue(all(not i.settings.move_video for i in items))
        with self.assertRaisesRegex(ValueError, "one at a time"):
            plan_items(self.videos, replace(self.settings, raw=Path("raw.json")))
        with self.assertRaisesRegex(ValueError, "Another queued"):
            plan_items(self.videos[:1], self.settings, reserved=[self.settings.folder])

    def test_mixed_queue_continues_after_bad_input_and_retries_only_unfinished(self):
        edit, transcript, slides = plan_items(self.videos, self.settings)
        transcript.settings = replace(transcript.settings, transcript_only=True)
        slides.pdfs = (self.pdf,)
        items = [edit, transcript, slides]
        self.assertEqual([i.action for i in items], ["Edit video", "Transcribe", "Match slides"])
        done = Mock()
        with patch("lecturecut.batch.process_video", side_effect=[ValueError(self.key), Path("b"), Path("a")]) as process, \
                patch.object(slides, "_match_slides", return_value=Path("c")) as scan:
            run_batch(items, Mock(), done, lambda: False, api_key=self.key)
            self.assertEqual([call.args for call in done.call_args_list], [(0, "Failed"), (1, "Done"), (2, "Done")])
            self.assertNotIn(self.key, repr(items))
            self.assertIsNone(scan.call_args.args[1])
            run_batch(items, Mock(), done, lambda: False, api_key=self.key)
            self.assertEqual([call.args[0] for call in process.call_args_list],
                             [edit.settings, transcript.settings, edit.settings])
            self.assertTrue(all(call.kwargs["api_key"] == self.key for call in process.call_args_list))
            scan.assert_called_once()
            self.assertEqual([i.result for i in items], [Path("a"), Path("b"), Path("c")])

    def test_daily_limit_skips_cloud_and_continues_local_work(self):
        items = plan_items(self.videos, self.settings)
        items[-1].pdfs = (self.pdf,)
        done = Mock()
        with patch("lecturecut.batch.process_video", side_effect=QuotaExhausted("daily")) as send, \
                patch.object(items[-1], "_match_slides", return_value=Path("local")):
            run_batch(items, Mock(), done, lambda: False, api_key=self.key)
            send.assert_called_once()
            self.assertEqual([c.args[1] for c in done.call_args_list], ["Failed", "Skipped", "Done"])

    def test_stop_does_not_start_the_next_recording(self):
        items = plan_items(self.videos, self.settings)
        done = Mock()
        with patch("lecturecut.batch.process_video", side_effect=InterruptedError) as send:
            run_batch(items, Mock(), done, lambda: False, api_key=self.key)
            send.assert_called_once()
            done.assert_called_once_with(0, "Stopped")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "Optional desktop player")
    def test_multi_select_reorder_consent_worker_and_open(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        from lecturecut.ui.batch_dialog import BatchDialog, NewSlidesDialog, NewVideoDialog

        app = QApplication.instance() or QApplication([])
        dialog = BatchDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        app.processEvents()

        def add_videos(setup):
            self.assertFalse(setup.confirm_cloud.isVisible())
            self.assertFalse(setup.transcript.model().item(1).isEnabled())
            setup.start.click()
            return setup.result()

        def add_slides(setup):
            setup.paths = [str(self.pdf)]
            setup.create()
            return setup.result()

        def result(settings, report, *, api_key):
            report(20, "Working")
            return settings.folder / "project.json"

        files = [([str(p) for p in self.videos[:2]], ""), ([str(self.videos[2])], "")]
        with patch.object(QFileDialog, "getOpenFileNames", side_effect=files), \
                patch.object(NewVideoDialog, "exec", add_videos), patch.object(NewSlidesDialog, "exec", add_slides), \
                patch.object(QMessageBox, "warning", side_effect=AssertionError("unexpected warning")), \
                patch("lecturecut.ui.batch_dialog.desktop_keys.current", return_value=(self.key, "Test")), \
                patch("lecturecut.batch.process_video", side_effect=result) as process, \
                patch.object(BatchItem, "_match_slides", return_value=Path("slides")):
            dialog.add_buttons[1].click()
            self.assertEqual(len(dialog.items), 2)
            dialog.confirm.click()
            self.assertTrue(dialog.start.isEnabled())
            dialog.add_buttons[2].click()
            self.assertFalse(dialog.start.isEnabled())
            self.assertFalse(dialog.items[-1].settings.folder.exists())
            dialog.up.click()
            self.assertEqual(dialog.items[1].action, "Match slides")
            self.assertFalse(dialog.items[1].cloud_inputs)
            dialog.confirm.click()
            dialog.start.click()
            self.assertFalse(dialog.remove.isEnabled())
            deadline = time.monotonic() + 10
            while dialog.job and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            self.assertIsNone(dialog.job)
            self.assertEqual(process.call_count, 2)
            self.assertEqual([dialog.table.item(i, 4).text() for i in range(3)], ["Done"] * 3)
            self.assertFalse(dialog.start.isEnabled())
            dialog.open_btn.click()
            self.assertEqual(dialog.timeline, Path("slides"))

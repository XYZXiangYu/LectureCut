"""Offline desktop review tests. The Qt integration test uses a temporary video."""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from lecturecut.media import probe, save_json, sha256
from lecturecut.editing.preview import PreviewMap, ReviewSession
from lecturecut.editing.render import export_timeline
from lecturecut.editing.timeline import load_timeline


def example():
    return dict(
        version=1, source=dict(fps="10", frames=100),
        words=[dict(text="Start.", start=.1, end=.6), dict(text="Um.", start=2.1, end=2.8),
               dict(text="Continue.", start=3.1, end=4.2)],
        semantic=dict(enabled=True, threshold=.90),
        cuts=[
            dict(id="cut_0001", start_frame=10, end_frame=20, reason="silence", enabled=True),
            dict(id="sem_s0002", kind="semantic", start_frame=20, end_frame=30, enabled=True,
                 word_start=1, word_end=2, reason="cut_filler", probability=.92,
                 manual_override=None, review=None),
        ],
    )


class PreviewTests(unittest.TestCase):
    def test_preview_window_ends_before_speech(self):
        # 1:07:39.80–1:07:40.48 at 25 fps, followed by "at" at 1:07:40.66.
        data = dict(source=dict(fps="25", frames=102000), settings=dict(silence_speed=4),
                    cuts=[dict(id="pause", start_frame=101495, end_frame=101512,
                               reason="silence", enabled=True)])
        clock = PreviewMap(data)
        end = clock.edited_time(4060.48)
        self.assertEqual(clock.playback_window(clock.edited_time(4059.8)), (4.25, end))
        self.assertEqual(clock.playback_window(clock.edited_time(4060.66))[0], 1)
        self.assertAlmostEqual(clock.source_time(end), 4060.48)

    def test_partial_semantic_overlap_and_media_clock(self):
        data = example()
        data["settings"] = dict(silence_speed=2.5)
        data["cuts"][1]["start_frame"] = 15
        clock = PreviewMap(data)
        self.assertAlmostEqual(clock.duration, 8.2)
        self.assertEqual(clock.skips[0].ids, ("sem_s0002",))
        self.assertAlmostEqual(clock.source_time(1.1), 1.25)
        self.assertAlmostEqual(clock.source_time(1.2), 3.)
        for t in (0., .9, 1., 1.1, 1.2, 3.2, 8.2):
            self.assertAlmostEqual(clock.from_media(clock.media_time(t)), t)
            self.assertAlmostEqual(clock.edited_time(clock.source_time(t)), t)

    def test_seek_join_and_recover_merged_skip(self):
        data = example()
        data["cuts"].append(dict(id="overlap", start_frame=25, end_frame=35, enabled=True))
        clock = PreviewMap(data)
        self.assertEqual(clock.duration, 7.5)
        self.assertEqual(clock.source_time(1.), 3.5)
        for t in (1., 1.5, 2., 3., 3.5):
            self.assertEqual(clock.edited_time(t), 1.)
        self.assertEqual(clock.crossed(.97, 1.).ids, ("cut_0001", "sem_s0002", "overlap"))
        self.assertIsNone(clock.crossed(1., 2.))
        for t in (0., .1, .9, 1., 3., clock.duration):
            self.assertAlmostEqual(clock.edited_time(clock.source_time(t)), t)

    def test_leading_trailing_and_fractional_rate(self):
        data = example()
        data["source"]["fps"] = "30000/1001"
        data["cuts"][0]["start_frame"] = 0
        data["cuts"][1].update(start_frame=90, end_frame=100)
        clock = PreviewMap(data)
        self.assertEqual(clock.crossed(-1., 0.).ids, ("cut_0001",))
        self.assertAlmostEqual(clock.source_time(0), 20 * 1001 / 30000)
        self.assertAlmostEqual(clock.source_time(clock.duration), 90 * 1001 / 30000)
        self.assertEqual(clock.crossed(clock.duration-.01, clock.duration).ids, ("sem_s0002",))
        self.assertEqual(clock.edited_time(clock.original), clock.duration)

    def test_edl_utf8_escaping(self):
        path = Path("Seminar, week 2; matière.mp4").resolve()
        name = path.as_posix()
        field = f"%{len(name.encode('utf-8'))}%{name}"
        self.assertEqual(PreviewMap(example()).edl(path),
                         f"edl://{field},0.000000000,1.000000000;{field},3.000000000,7.000000000")


class SessionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "lecture.mp4"
        self.path = self.source.with_name("timeline.json")
        self.source.write_bytes(b"original")
        self.data = example()
        self.data["source"].update(path=self.source.name, sha256=sha256(self.source))
        save_json(self.path, self.data)

    def test_last_skip_restore_save_and_reset(self):
        s = ReviewSession(self.path)
        s.change(s.clock.skips[0].ids, False)
        self.assertEqual(s.clock.duration, 10)
        self.assertTrue(s.dirty)
        self.assertEqual(self.data, load_timeline(self.path))
        s.history()
        self.assertFalse(s.dirty)
        s.history(redo=True)
        s.change(threshold=.5)
        self.assertEqual(s.clock.duration, 10)
        s.save()
        self.assertFalse(s.dirty)
        reopened = ReviewSession(self.path)
        self.assertEqual(s.snapshot(), reopened.snapshot())
        self.assertIs(reopened.cuts["sem_s0002"]["manual_override"], False)
        reopened.change(["sem_s0002"], None)
        self.assertEqual(reopened.clock.duration, 9)
        self.assertEqual(self.source.read_bytes(), b"original")

    def test_guardrails_and_layer_toggle(self):
        self.data["cuts"][1].update(review="internal pause", enabled=False)
        save_json(self.path, self.data)
        s = ReviewSession(self.path)
        s.change(threshold=.01)
        self.assertFalse(s.cuts["sem_s0002"]["enabled"])
        s.change(["sem_s0002"], True)
        s.change(enabled=False)
        self.assertEqual(s.clock.duration, 9)
        s.change(enabled=True)
        self.assertEqual(s.clock.duration, 8)
        with self.assertRaises(ValueError):
            s.change(threshold=1.1)

    def test_invalid_cut_rolls_back(self):
        self.data["cuts"][0].update(start_frame=0, end_frame=100, enabled=False)
        save_json(self.path, self.data)
        s = ReviewSession(self.path)
        with self.assertRaisesRegex(ValueError, "entire recording"):
            s.change(["cut_0001"], True)
        self.assertFalse(s.dirty)
        self.assertEqual(s.clock.duration, 9)
        self.assertEqual(s.undo_stack, [])

    def test_external_change_and_source_identity(self):
        s = ReviewSession(self.path)
        s.change(threshold=.6)
        self.path.write_bytes(self.path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "outside"):
            s.save()
        self.assertEqual(load_timeline(self.path), self.data)
        self.source.write_bytes(b"replacement")
        with self.assertRaisesRegex(ValueError, "changed"):
            ReviewSession(self.path)

    def test_silence_only(self):
        self.data.pop("semantic")
        self.data["cuts"].pop()
        save_json(self.path, self.data)
        s = ReviewSession(self.path)
        s.change(["cut_0001"], False)
        self.assertEqual(s.clock.duration, 10)
        with self.assertRaises(ValueError):
            s.change(threshold=.7)

    def test_export_protects_inputs_and_existing_files(self):
        with self.assertRaisesRegex(ValueError, "overwrite"):
            export_timeline(self.path, self.data, self.source)
        out = self.path.with_name("lecture copy.mp4")
        for ext in (".mp4", ".vtt", ".srt"):
            out.with_suffix(ext).write_text("original")

        def cancel(percent, message):
            if percent == 99:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            export_timeline(self.path, self.data, out, subtitles_only=True, progress=cancel)
        for ext in (".mp4", ".vtt", ".srt"):
            self.assertEqual(out.with_suffix(ext).read_text(), "original")

        def external_edit(percent, message):
            if percent == 99:
                out.with_suffix(".srt").write_text("changed by another editor")

        with self.assertRaisesRegex(ValueError, "changed during export"):
            export_timeline(self.path, self.data, out, subtitles_only=True, progress=external_edit)
        self.assertEqual(out.with_suffix(".srt").read_text(), "changed by another editor")
        self.assertEqual(out.with_suffix(".vtt").read_text(), "original")

    def test_video_caption_options_require_video_and_cues_before_replacing_outputs(self):
        out = self.path.with_name("original export.mp4")
        out.write_bytes(b"keep")
        empty = dict(self.data, words=[], cuts=[])
        for option in (dict(embed_subtitles=True), dict(burn_subtitles=True)):
            with self.assertRaisesRegex(ValueError, "MP4 export"):
                export_timeline(self.path, self.data, out, subtitles_only=True, **option)
            with self.assertRaisesRegex(ValueError, "no subtitles"):
                export_timeline(self.path, empty, out, **option)
        self.assertEqual(out.read_bytes(), b"keep")

    def test_interrupted_audio_generator_releases_staging_files(self):
        self.data["source"].update(audio_stream=1, video_stream=0, channels=1)
        suspended = []

        def decode(source, stream, rate, channels, target, **kwargs):
            target.write_bytes(b"\0" * 80000)

        def interrupt(args, *, blocks, **kwargs):
            suspended.append(blocks)
            next(blocks)
            raise InterruptedError()

        out = self.path.with_name("cancelled.mp4")
        with patch("lecturecut.editing.render.decode_pcm", decode), patch("lecturecut.editing.render.run_ffmpeg", interrupt):
            with self.assertRaises(InterruptedError):
                export_timeline(self.path, self.data, out)
        self.assertIsNone(suspended[0].gi_frame)
        self.assertEqual(set(out.parent.iterdir()), {self.source, self.path})


@unittest.skipUnless(shutil.which("ffmpeg") and importlib.util.find_spec("PySide6")
                     and importlib.util.find_spec("mpv"), "Requires the optional player and FFmpeg")
class DesktopTests(unittest.TestCase):
    def test_custom_playback_speed(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from lecturecut.ui.player_widgets import PlaybackSpeed

        app = QApplication.instance() or QApplication([])
        speed = PlaybackSpeed()
        speed.show()
        self.addCleanup(speed.close)
        app.processEvents()
        QTest.mouseClick(speed.lineEdit(), Qt.LeftButton)
        self.assertEqual(speed.lineEdit().selectedText(), "1×")
        changes = []
        speed.speedChanged.connect(lambda: changes.append(speed.value))
        for text, expected in [("2,25", 2.25), ("", 2.25), ("0", 2.25), ("5", 2.25),
                               ("abc", 2.25), ("0.25x", .25), ("4", 4)]:
            speed.setFocus()
            speed.lineEdit().selectAll()
            previous = speed.value
            QTest.keyClick(speed, Qt.Key_Backspace)
            QTest.keyClicks(speed, text)
            self.assertEqual(speed.value, previous)
            QTest.keyClick(speed, Qt.Key_Return)
            self.assertEqual(speed.value, expected)
            self.assertEqual(speed.currentText(), f"{expected:g}×")
        speed.setCurrentIndex(speed.findText("1×"))
        self.assertEqual(changes, [2.25, .25, 4, 1])

    def test_startup_prefers_explicit_path_and_recovers_from_stale_projects(self):
        from PySide6.QtCore import QSettings
        from lecturecut.ui import player

        with tempfile.TemporaryDirectory() as folder, patch.object(player, "QApplication") as app, \
                patch.object(player, "Player") as window, patch.object(player, "ProjectDialog") as dialog, \
                patch.object(player, "QMessageBox") as messages:
            root = Path(folder)
            settings = QSettings(str(root / "test.ini"), QSettings.IniFormat)
            last = root / "last.json"
            last.touch()
            settings.setValue("lastTimeline", str(last))
            app.instance.return_value.exec.return_value = 0
            with patch.object(player, "QSettings", return_value=settings):
                player.main()
                window.assert_called_once_with(last, preferences=settings)
                other = root / "other.json"
                player.main(other)
                window.assert_called_with(other, preferences=settings)
                dialog.assert_not_called()
                window.side_effect = [ValueError("Original video missing"), window.return_value]
                dialog.return_value.timeline = other
                dialog.return_value.processed = False
                player.main()
                messages.warning.assert_called_once()
                window.assert_called_with(other, preferences=settings)
                last.unlink()
                dialog.return_value.exec.return_value = 0
                self.assertEqual(player.main(), 0)
                self.assertEqual(dialog.call_count, 2)

    def test_stalled_clock_cannot_extend_or_restart_speed_boost(self):
        from unittest.mock import Mock
        from lecturecut.ui.player import Player

        data = example()
        data["settings"] = dict(silence_speed=4)
        ui = Mock(clock=PreviewMap(data), original=False, running=True, position=1.,
                  boost_window=None, applied_speed=1., _closed=False, _loading=None)
        ui.speed.value = 1.
        ui.mpv.time_pos = None
        ui.update_speed = lambda: Player.update_speed(ui)
        with patch("lecturecut.ui.player.time.monotonic", return_value=10.) as now:
            ui.update_speed()
            self.assertGreater(ui.mpv.speed, 1)
            now.return_value = 10.4
            Player.tick(ui)
            self.assertEqual(ui.mpv.speed, 1)
            ui.position += .01
            ui.update_speed()
            self.assertEqual(ui.mpv.speed, 1)

    def test_live_playback_and_edits(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings, Qt, QTimer
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        from lecturecut.ui.player import Player

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "test, lecture; 1.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=10",
                            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "10",
                            "-c:v", "libx264", "-c:a", "aac", str(video)], check=True)
            data = example()
            data["source"].update(path=video.name, sha256=sha256(video), channels=2,
                                  video_stream=0, audio_stream=1)
            path = video.with_name("timeline.json")
            save_json(path, data)
            try:
                prefs = QSettings(str(video.with_suffix(".ini")), QSettings.IniFormat)
                ui = Player(path, mpv_options={"vo": "null", "ao": "null"}, preferences=prefs)
            except (OSError, ImportError) as exc:
                self.skipTest(f"libmpv unavailable: {exc}")

            def wait_for(condition):
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    QTest.qWait(30)
                    if ui._loading is None and condition():
                        return
                self.fail(f"Playback timed out at {ui.position}: {ui.status.text()}")

            try:
                ui.show()
                self.assertEqual(prefs.value("lastTimeline"), str(path.resolve()))
                ui.activateWindow()
                wait_for(lambda: ui.mpv.duration == 8)
                self.assertTrue(ui.silence_speed.isHidden())
                ui.silence_speed.setValue(2)
                ui.silence_mode.setCurrentIndex(1)
                wait_for(lambda: ui.mpv.duration == 9)
                self.assertTrue(ui.silence_speed.isVisible())
                self.assertEqual(ui.clock.duration, 8.5)
                ui.seek(1.2)
                wait_for(lambda: ui.mpv.speed == 2)
                self.assertAlmostEqual(ui.source_position(), 1.4, delta=.11)
                ui.speed.setCurrentIndex(ui.speed.findText("2×"))
                self.assertEqual(ui.mpv.speed, 4)
                ui.speed.setEditText("1.35")
                ui.speed.lineEdit().editingFinished.emit()
                self.assertAlmostEqual(ui.mpv.speed, 2.7)
                ui.speed.setCurrentIndex(ui.speed.findText("1×"))
                ui.seek(0)
                wait_for(lambda: ui.mpv.speed == 1)
                ui.undo.click()
                wait_for(lambda: ui.mpv.duration == 8)
                self.assertTrue(ui.silence_speed.isHidden())
                self.assertEqual([r["text"] for r in ui.rows.rows], ["Start.", "", "Um.", "Continue."])
                self.assertIn("Silence removed", ui.rows.rows[1]["label"])
                self.assertIn("Filler removed", ui.rows.rows[2]["label"])
                # The silence and filler share one jump, followed by kept speech.
                for r in ui.rows.rows[1:3]:
                    self.assertAlmostEqual(r["edited_start"], 1.)
                    self.assertAlmostEqual(r["edited_end"], 1.)
                self.assertAlmostEqual(ui.rows.rows[-1]["edited_start"], 1.1)
                self.assertAlmostEqual(ui.rows.rows[-1]["start"], 3.1)
                ui.search.setText("00:03")
                self.assertEqual(ui.selected()["text"], "Continue.")
                ui.search.setText("00:01")
                self.assertEqual(ui.rows.rowCount(), 3)
                ui.search.setText("filler")
                self.assertEqual(ui.rows.rowCount(), 1)
                self.assertEqual(ui.selected()["id"], "sem_s0002")
                self.assertEqual(ui.edited_range.text(), "00:01.00")
                self.assertEqual(ui.original_range.text(), "00:02.00–00:03.00")
                ui.search.clear()
                ui.play_btn.click()
                wait_for(lambda: ui.last_jump is not None)
                QTest.keyClick(ui, Qt.Key_R)
                wait_for(lambda: ui.mpv.duration == 10)
                self.assertAlmostEqual(ui.rows.rows[-1]["edited_start"], 3.1)
                self.assertTrue(ui.session.dirty)
                self.assertTrue(ui.running)
                ui.play_btn.click()
                ui.undo.click()
                wait_for(lambda: ui.mpv.duration == 8)
                self.assertFalse(ui.session.dirty)
                ui.seek(5)
                wait_for(lambda: abs(ui.source_position()-7) < .11)
                ui.threshold.setValue(980)
                wait_for(lambda: ui.mpv.duration == 9)
                self.assertAlmostEqual(ui.rows.rows[-1]["edited_start"], 2.1)
                self.assertAlmostEqual(ui.rows.rows[-1]["start"], 3.1)
                self.assertFalse(any(r["active"] and not r["silence"] for r in ui.rows.rows))
                self.assertAlmostEqual(ui.source_position(), 7., delta=.11)
                ui.undo.click()
                wait_for(lambda: ui.mpv.duration == 8)
                self.assertAlmostEqual(ui.rows.rows[-1]["edited_start"], 1.1)
                ui.filter.setCurrentIndex(2)
                ui.preview_btn.click()
                wait_for(lambda: ui.original and ui.running)
                ui.edit_btn.click()
                wait_for(lambda: not ui.original and ui.running)
                wait_for(lambda: ui.audition is None)
                self.assertFalse(ui.running)
                self.assertAlmostEqual(ui.source_position(), 7., delta=.11)
                ui.restore_btn.click()
                wait_for(lambda: ui.mpv.duration == 9)
                ui.filter.setCurrentIndex(0)
                self.assertTrue(ui.rows.rows[2]["restored"])
                out = video.with_name("new export.mp4")
                updates = []
                ui.progress.valueChanged.connect(updates.append)
                def configure_export():
                    dialog = app.activeModalWidget()
                    dialog.browse()
                    dialog.advanced.embed_subtitles.click()
                    dialog.advanced.burn_subtitles.click()
                    dialog.advanced.toggle.click()
                    dialog.advanced.preset.setCurrentText("fast")
                    dialog.advanced.crf.setValue(23)
                    dialog.advanced.toggle.click()
                    dialog.accept()

                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(out), "")), \
                        patch.object(QMessageBox, "warning") as warn:
                    QTimer.singleShot(0, configure_export)
                    ui.export_btn.click()
                    self.assertEqual(ui.export_job.data["output"]["preset"], "fast")
                    self.assertEqual(ui.export_job.data["output"]["crf"], 23)
                    self.assertTrue(ui.export_job.data["output"]["embed_subtitles"])
                    self.assertTrue(ui.export_job.data["output"]["burn_subtitles"])
                    self.assertEqual(ui.session.data.get("output"), data.get("output"))
                    self.assertFalse(ui.export_btn.isEnabled())
                    self.assertTrue(ui.progress.isVisible())
                    ui.undo.click()  # Changes during encoding must not affect the snapshot.
                    deadline = time.monotonic() + 15
                    while ui.export_job and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(.01)
                    self.assertIsNone(ui.export_job)
                    warn.assert_not_called()
                    self.assertTrue(ui.export_btn.isEnabled())
                    self.assertEqual(updates[-1], 100)
                    self.assertEqual(sorted(updates), updates)
                    self.assertIn(98, updates)
                    rendered = probe(out)
                    self.assertAlmostEqual(float(rendered["format"]["duration"]), 9, delta=.025)
                    self.assertEqual(rendered["streams"][2]["codec_name"], "mov_text")
                    for ext in (".srt", ".vtt"):
                        text = out.with_suffix(ext).read_text(encoding="utf-8")
                        self.assertIn("Um.", text)
                        self.assertIn("00:00:02", text)
                    self.assertEqual(load_timeline(path), data)
                    with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                        QTimer.singleShot(0, configure_export)
                        ui.export_btn.click()
                        self.assertIsNone(ui.export_job)
                ui.redo.click()
                ui.save_btn.click()
                self.assertIs(ReviewSession(path).cuts["sem_s0002"]["manual_override"], False)
                first = path
                ui.load(6., True, False)
                wait_for(lambda: abs(ui.source_position() - 6.) < .11)

                # Two pauses with 0.3s of protected audio between them.
                data["cuts"][0]["end_frame"] = 14
                data["cuts"].append(dict(data["cuts"][0], id="cut_0002", start_frame=17, end_frame=20))
                path = video.with_name("second.json")
                save_json(path, data)
                self.assertTrue(ui.open_project(path))
                self.assertEqual(prefs.value("lastTimeline"), str(path.resolve()))
                with patch.object(QMessageBox, "warning"):
                    self.assertFalse(ui.open_project(video.with_name("missing.json")))
                self.assertEqual(prefs.value("lastTimeline"), str(path.resolve()))
                wait_for(lambda: len(ui.rows.rows) == 4)
                self.assertAlmostEqual(ui.position, 0., delta=.11)
                ui.list.setCurrentIndex(ui.rows.index(1, 0))
                self.assertEqual(ui.selected()["ids"], ("cut_0001", "cut_0002"))
                self.assertIn("0.7s", ui.selected()["label"])
                self.assertAlmostEqual(ui.selected()["edited_end"], 1.3)
                ui.toggle_selected()
                self.assertTrue(ui.selected()["restored"])
                ui.undo.click()
                ui.filter.setCurrentIndex(1)
                self.assertEqual(ui.rows.rowCount(), 2)
                ui.filter.setCurrentIndex(6)
                self.assertEqual(ui.rows.rows[0]["ids"], ("cut_0001", "cut_0002"))
                ui.search.setText("cut_0002")
                self.assertEqual(ui.selected()["ids"], ("cut_0002",))

                # Both projects reference the same recording. The temporary
                # cut audition must not replace the second project's position.
                ui.load(8., False, False)
                wait_for(lambda: abs(ui.source_position() - 8.) < .11)
                ui.preview_selected()
                self.assertTrue(ui.open_project(first))
                wait_for(lambda: abs(ui.source_position() - 6.) < .11)
                self.assertFalse(ui.running)
                self.assertFalse(ui.original)
                self.assertFalse(ui.session.dirty)
                self.assertTrue(ui.open_project(path))
                wait_for(lambda: abs(ui.source_position() - 8.) < .11)
                ui.load(5., False, False)
                wait_for(lambda: abs(ui.source_position() - 5.) < .11)
                ui.close()
                data["settings"] = dict(silence_speed=4)
                save_json(path, data)
                ui = Player(path, mpv_options={"vo": "null", "ao": "null"}, preferences=prefs)
                wait_for(lambda: abs(ui.source_position() - 5.) < .11)
                self.assertFalse(ui.running)
                self.assertEqual(load_timeline(path), data)
            finally:
                ui.throttle.stop()
                ui.session.saved = ui.session.snapshot()
                ui.close()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()

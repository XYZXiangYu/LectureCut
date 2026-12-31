"""Offline transcript alignment, correction and player tests using synthetic lectures."""

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from lecturecut.slides.explanation_match import align, match, segment
from lecturecut.slides.explanations import ExplanationTrack, Explanations, Passage, validate_words, visible_pages, visual_id
from lecturecut.media import save_json
from lecturecut.slides.slides import Alignment, Deck, Page, SlideTrack, Visit, create_project

A, B, C = Page("first", 2), Page("second", 2), Page("first", 4)
DECKS = (Deck("one.pdf", "first", 6, 2, 5), Deck("two.pdf", "second", 3, 1, 3))
SLIDES = Alignment(DECKS, (Visit(0, 20, A), Visit(20, 40, B), Visit(40, 60, C)), scanned=True)


def timed(text, start, step=.4, speaker=None):
    return [dict(text=token, start=start+i*step, end=start+(i+1)*step, speaker=speaker)
            for i, token in enumerate(text.split())]


def assigned(passages):
    return [p.page for p in passages for _ in range(p.start, p.end)]


class LocalMatchingTests(unittest.TestCase):
    def assert_lossless(self, words, passages):
        self.assertEqual(list(range(len(words))), [i for p in passages for i in range(p.start, p.end)])
        self.assertEqual([x["text"] for x in words], [
            word["text"] for p in passages for word in words[p.start:p.end]])

    def test_compare_compound_sentence_and_split_after_pause(self):
        left = timed("That concludes our overview of Newtonian mechanics", 16)
        right = timed("and this is the introduction to optics.", 19)
        other = timed("Is light a wave?", 28, speaker="Student")
        words = left + right + other + timed("Yes.", 32, speaker="Professor")
        before = json.dumps(words)
        res = align(words, SLIDES, {A: "Newtonian mechanics", B: "Introduction to optics", C: "Other"})
        self.assertEqual(assigned(res), [A]*len(left) + [B]*(len(right)+len(other)+1))
        self.assert_lossless(words, res)
        self.assertEqual(json.dumps(words), before)
        self.assertTrue(any(p.start == len(left)+len(right) for p in res))
        self.assertTrue(any(p.start == len(words)-1 for p in res))
        w = timed("Before a very long pause", 1) + timed("and its end.", 15)
        self.assertEqual([p.start for p in segment(w, SLIDES.visits)], [0, 5])

    def test_anticipation_recap_and_uninformative_image_only_slides(self):
        words = timed("Let's switch to the next example.", 18.3) + timed("It has two parts.", 23)
        result = align(words, SLIDES, {A: "", B: "", C: ""})
        self.assertTrue(result[0].review)
        self.assertEqual(assigned(result), [B]*len(words))
        recap = timed("We have just covered light.", 20.1) + timed("Those were the main points.", 25)
        new = timed("What is a molecule?", 34)
        result = align(recap + new, SLIDES, {})
        self.assertEqual(assigned(result), [A]*len(recap) + [B]*len(new))
        self.assertTrue(result[0].review)

    def test_vocabulary_keeps_single_thought_after_page_turn(self):
        words = timed("The answer involves gravity mass and acceleration together.", 18.6)
        result = align(words, SLIDES, {A: "Gravity mass and acceleration together", B: "Optics"})
        self.assertEqual(assigned(result), [A]*len(words))
        self.assertEqual(visible_pages(words, SLIDES.visits, 0, len(words)), (A, B))
        self.assertTrue(result[0].review)

    def test_distant_cross_deck_reference_and_return(self):
        words = timed("Remember the earlier glacier retreat and ice sheet diagram.", 51)
        slides = replace(SLIDES, visits=(Visit(0, 12, B), Visit(12, 60, A)))
        docs = {Page("first", i): f"Introduction topic {i}" for i in range(1, 25)}
        docs[B] = "Glacier retreat and ice sheet diagram"
        result = align(words, slides, docs)
        self.assertIn(B, (result[0].page, *result[0].related))
        self.assertTrue(result[0].review)

    def test_explicit_backward_reference_ignores_a_more_similar_future_slide(self):
        words = timed("Remember the earlier glacier retreat and ice sheet diagram.", 31)
        docs = {A: "Glacier retreat and ice sheet", B: "Wind",
                C: "Remember the earlier glacier retreat and ice sheet diagram"}
        p = align(words, SLIDES, docs)[0]
        self.assertIn(A, (p.page, *p.related))
        self.assertNotIn(C, (p.page, *p.related))
        visits = (Visit(0, 31.6, B), Visit(31.6, 32, A), Visit(32, 60, B))
        self.assertEqual(visible_pages(words, visits, 0, len(words)), (B, A, B))

    def test_brief_navigation_and_unknown_region(self):
        slides = replace(SLIDES, visits=(Visit(0, 19.5, A), Visit(19.5, 20, C),
                         Visit(20, 31, B), Visit(31, 47, None), Visit(47, 60, A)))
        text = timed("Here is a second example.", 19.2)
        aside = timed("A short break.", 39)
        back = timed("Back to the lecture.", 53)
        words = text + aside + back
        result = align(words, slides, {})
        self.assertEqual(assigned(result), [B]*len(text)+[None]*len(aside)+[A]*len(back))
        self.assertTrue(result[1].review)
        self.assert_lossless(words, result)

    def test_word_timing_and_partition_guards(self):
        for words in ([], timed("bad.", -1), timed("bad.", 8),
                      timed("bad.", 2)+timed("order.", 1), timed("bad.", float("nan"))):
            with self.assertRaises(ValueError):
                validate_words(words, 6)
        for items in ((Passage(1, 3, A),), (Passage(0, 2, A), Passage(1, 3, B)),
                      (Passage(0, 3, A, (A,)),), (Passage(0, 3, A, (B, B)),),
                      (Passage(0, 2, A),), (Passage(0, 3, A, review=True, manual=True),)):
            with self.assertRaises(ValueError):
                Explanations(items).validate(3)


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "timeline.json"
        self.source = dict(fps="10", frames=600, sha256="test")
        self.slides = SlideTrack(self.path, self.source)
        self.slides.change(SLIDES)
        self.words = timed("Red blue green.", 10) + timed("One two three.", 30) + timed("Question?", 45)
        self.track = ExplanationTrack(self.slides, self.words)
        self.auto = Explanations((Passage(0, 3, A), Passage(3, 6, B), Passage(6, 7, C)),
                                 visual_id(SLIDES), self.track.timing)
        self.track.accept(self.auto)

    def test_edit_assign_split_shift_unlock_and_rematch(self):
        state = self.auto.split(0, 1).assign(1, B, (C, A)).boundary(1, 4)
        self.track.change(state)
        reopened = ExplanationTrack(self.slides, self.words)
        self.assertEqual(state, reopened.alignment)
        self.assertEqual(reopened.page_text(B), "blue green.\n\nOne two three.")
        self.assertEqual(reopened.page_text(C), "Question?")
        self.assertEqual(reopened.page_text(A), "Red")
        self.assertEqual(reopened.at_time(10.4), 1)
        self.assertEqual(reopened.at_time(60), 3)
        self.assertFalse(self.path.exists())
        locks = [p for p in state.passages if p.manual]
        again = align(self.words, SLIDES, {}, locks=locks)
        self.assertEqual([p for p in again if p.manual], locks)
        self.assertEqual(assigned(again), [A, B, B, B, B, B, C])
        self.assertFalse(state.unlock(1).passages[1].manual)
        self.track.history()
        self.assertEqual(self.track.alignment, self.auto)
        self.track.history(True)
        self.assertEqual(self.track.alignment, state)
        for edit in (lambda: state.split(0, 0), lambda: state.boundary(0, 4)):
            with self.assertRaises(ValueError):
                edit()

    def test_page_text_after_moving_a_boundary_across_speakers_and_returning(self):
        words = timed("Red blue green.", 10, speaker="Lecturer") + \
                timed("One two three.", 12, speaker="Student") + timed("Question?", 45, speaker="Lecturer")
        # Build a fresh source, since a change to speaker identity invalidates saved indices.
        self.track.path.unlink()
        track = ExplanationTrack(self.slides, words)
        state = replace(self.auto, timing=track.timing)
        track.accept(state.boundary(0, 4).assign(1, B, (A,)).assign(2, A))
        self.assertEqual(track.page_text(A), "Lecturer — Red blue green.\n\nStudent — One\n\nLecturer — Question?")
        self.assertEqual(track.page_text(B), "Student — two three.")

    def test_changed_slide_file_blocks_a_rematch_or_edit(self):
        before = self.track.path.read_bytes()
        self.slides.path.write_bytes(self.slides.path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "changed outside"):
            self.track.accept(self.auto)
        with self.assertRaisesRegex(ValueError, "changed outside"):
            self.track.change(self.auto.assign(0, B))
        self.assertEqual(self.track.path.read_bytes(), before)
        self.assertEqual(self.track.alignment, self.auto)

    def test_stale_source_range_protection_reorder_external_write(self):
        self.slides.change(SLIDES.configure(DECKS[::-1]))
        self.assertFalse(self.track.stale)
        self.track.change(self.auto.assign(0, B, (C,)))
        self.slides.change(SLIDES.configure([DECKS[0]]))
        self.assertTrue(self.track.stale)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.track.accept(self.auto)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            match(self.track)
        self.track.path.write_bytes(self.track.path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "changed outside"):
            self.track.history()
        self.assertTrue(self.track.alignment.passages[0].manual)

    def test_transcript_retiming_does_not_drop_locks_or_accept_different_words(self):
        self.track.change(self.auto.assign(1, None))
        def reopen(**change):
            return ExplanationTrack(self.slides, [dict(self.words[0], **change), *self.words[1:]])
        retimed = reopen(start=9.9)
        self.assertTrue(retimed.stale)
        self.assertTrue(retimed.alignment.passages[1].manual)
        with self.assertRaisesRegex(ValueError, "text or speaker"):
            reopen(text="Changed")
        with self.assertRaisesRegex(ValueError, "text or speaker"):
            reopen(speaker="Someone else")
        self.track.path.write_text("null", encoding="utf-8")
        with self.assertRaises(ValueError):
            reopen()

    def test_link_moved_word_file_and_source_identity(self):
        path = self.path.with_name("raw.json")
        save_json(path, self.words)
        e = ExplanationTrack(self.slides, [], link=path)
        self.assertEqual(ExplanationTrack(self.slides, []).words, self.words)
        moved = path.with_name("elsewhere.json")
        path.rename(moved)
        with self.assertRaises(FileNotFoundError):
            ExplanationTrack(self.slides, [])
        moved.rename(path)
        save_json(path, self.words[:-1])
        with self.assertRaisesRegex(ValueError, "changed"):
            e.change(e.alignment.assign(0, A))
        save_json(path, dict(source=dict(sha256="wrong"), words=self.words))
        with self.assertRaisesRegex(ValueError, "different recording"):
            ExplanationTrack(self.slides, [], link=path)
        path2 = path.with_name("moved.json")
        save_json(path2, self.words)
        linked = ExplanationTrack(self.slides, [], link=path2)
        self.assertEqual(linked.link, path2.name)
        self.assertEqual(linked.alignment, self.auto)


DESKTOP = all(importlib.util.find_spec(m) for m in ("PySide6", "pypdfium2", "mpv"))


@unittest.skipUnless(DESKTOP and shutil.which("ffmpeg"), "Requires desktop player and FFmpeg")
class ExplanationPlayerTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from tests.test_slides import make_pdf
        self.app = QApplication.instance() or QApplication([])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        video = root / "example.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x240:r=10",
                        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
                        "-t", "12", "-c:v", "libx264", "-c:a", "aac", str(video)], check=True)
        a, b = root / "A.pdf", root / "B.pdf"
        make_pdf(a, [2, 4])
        make_pdf(b, [8, 10])
        self.project = create_project(video, [a, b], root / "project")
        data = json.loads(self.project.read_text(encoding="utf-8"))
        self.slides = SlideTrack(self.project, data["source"])
        first, second = self.slides.alignment.decks
        self.a, self.b = Page(first.id, 2), Page(second.id, 1)
        self.slides.change(Alignment((first, second), (Visit(0, 6, self.a), Visit(6, 12, self.b)),
                                     scanned=True))
        self.raw = root / "raw.json"
        self.words = timed("The result was important.", 1) + timed("Let's switch to steam engines.", 5) + \
                     timed("The engine starts here.", 8)
        save_json(self.raw, self.words)
        self.data = data

    def wait(self, fn):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self.app.processEvents()
            if fn():
                return
            time.sleep(.01)
        self.fail("Player did not reach expected state")

    def test_add_transcript_to_slide_project_and_match(self):
        self.check_transcribe_slides(scanned=True)

    def test_study_replay_return_and_personal_notes(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QInputDialog, QPushButton
        from lecturecut.ui.player import Player
        track = ExplanationTrack(self.slides, [], link=self.raw)
        track.accept(match(track))
        try:
            ui = Player(self.project, mpv_options={"vo": "null", "ao": "null"})
        except (OSError, ImportError) as exc:
            self.skipTest(f"libmpv unavailable: {exc}")
        try:
            ui.show()
            reader = ui.study
            self.wait(lambda: ui._loading is None)
            self.assertTrue(reader.isVisible())
            self.assertFalse(ui.surface.isVisible())
            self.assertEqual(reader.pages, [Page(self.a.deck, 1), self.a, self.b, Page(self.b.deck, 2)])
            reader.step(-1)
            self.assertIsNone(reader.current)
            self.assertFalse(reader.cards)
            reader.leave.emit()
            self.assertEqual(ui.explanations.displayed, Page(self.a.deck, 1))
            self.assertIsNone(ui.explanations.current)
            ui.study_btn.click()
            reader.step(1)
            self.wait(lambda: not reader.image.page.isNull())
            self.assertEqual(reader.pages[reader.pick.currentIndex()], self.b)
            controls = {b.text(): b for b in reader.cards[0].findChildren(QPushButton)}
            with patch.object(QInputDialog, "getMultiLineText", return_value=("Check the example", True)):
                controls["Add note"].click()
                QTest.mouseClick(reader.image, Qt.RightButton, pos=reader.image.rect().center())
            self.assertIn(0, reader.image.pins)
            controls["Rewatch"].click()
            self.wait(lambda: ui._loading is None)
            self.assertTrue(ui.surface.isVisible())
            self.assertTrue(ui.original)
            self.assertEqual(ui.audition.key, "study")
            self.assertEqual(ui.study_btn.text(), "Back to slides")
            self.assertEqual(ui.study_btn.objectName(), "primary")
            self.assertAlmostEqual(ui.position, 5, delta=.6)
            ui.escape()
            self.assertTrue(reader.isVisible())
            self.assertEqual(reader.pick.currentIndex(), 2)
            self.assertFalse(ui.running)
            reader.leave.emit()
            ui.study_btn.click()
            self.assertIn("Check the example", reader.personal.values())
            self.assertEqual(reader.pick.currentIndex(), 2)
            self.assertIn(0, reader.image.pins)
            QTest.mouseClick(reader.image, Qt.LeftButton, pos=reader.image.rect().center())
            self.assertEqual(reader.selected, 0)
            reader.cards[0].findChild(QPushButton, "watch").click()
            self.wait(lambda: reader.isVisible())
            self.assertFalse(ui.running)
            self.assertEqual(reader.pick.currentIndex(), 2)
        finally:
            ui.close()

    def test_general_discussion_keeps_last_visible_slide(self):
        from lecturecut.ui.player import Player
        self.slides.change(replace(self.slides.alignment, visits=(
            Visit(0, 3, self.a), Visit(3, 7, None), Visit(7, 12, self.b))))
        track = ExplanationTrack(self.slides, [], link=self.raw)
        track.accept(match(track))
        for i in range(len(track.alignment.passages)):
            track.change(track.alignment.assign(i, None))
        try:
            ui = Player(self.project, mpv_options={"vo": "null", "ao": "null"})
        except (OSError, ImportError) as exc:
            self.skipTest(f"libmpv unavailable: {exc}")
        try:
            ui.show()
            self.assertIn("Page 2", ui.study.position.text())
            ui.leave_study()
            panel = ui.explanations
            panel.sync(9)
            self.assertEqual(panel.displayed, self.b)
            panel.sync(5)
            self.assertEqual(panel.displayed, self.a)
            self.assertIsNone(panel.state.passages[panel.current].page)
        finally:
            ui.close()

    def test_import_scan_and_match(self):
        self.check_transcribe_slides(scanned=False)

    def test_slide_scan_overlaps_transcription_and_preserves_completed_work(self):
        from threading import Event
        from lecturecut.pipeline import VideoSettings, process_video
        from lecturecut.editing.preview import ReviewSession
        expected = self.slides.alignment
        self.slides.change(Alignment(expected.decks, (Visit(0, self.slides.duration, None),)))
        session = ReviewSession(self.project)
        settings = VideoSettings(session.source, self.project.parent, transcript_only=True,
                                 slide_project_digest=session.digest, move_video=False)
        scanning, uploading = Event(), Event()
        messages = []

        def scan(video, stream, track, progress):
            progress(40, "Scanning")
            scanning.set()
            if not uploading.wait(5):
                raise RuntimeError("Transcription never started")
            return expected

        def transcribe(settings, info, raw, report, key):
            self.assertTrue(scanning.wait(5))
            report(.5, "Transcribing")
            uploading.set()
            shutil.copyfile(self.raw, raw)

        with patch("lecturecut.slides.slide_match.scan", side_effect=scan) as local, \
                patch("lecturecut.pipeline._transcribe", side_effect=transcribe) as cloud:
            process_video(settings, lambda pct, text: messages.append(text), api_key="test")
            local.assert_called_once()
            cloud.assert_called_once()
        self.assertIn("Transcribing · Matching slides 40%", messages)
        reopened = ReviewSession(self.project)
        self.assertEqual(SlideTrack(self.project, reopened.data["source"]).alignment, expected)
        self.assertEqual(len(reopened.data["words"]), len(self.words))

    def test_slide_failure_keeps_transcript_without_retrying_gemini(self):
        from lecturecut.pipeline import VideoSettings, process_video
        from lecturecut.editing.preview import ReviewSession
        self.slides.change(Alignment(self.slides.alignment.decks, (Visit(0, self.slides.duration, None),)))
        before = self.slides.path.read_bytes()
        session = ReviewSession(self.project)
        settings = VideoSettings(session.source, self.project.parent, transcript_only=True,
                                 slide_project_digest=session.digest, move_video=False)
        warnings = []
        with patch("lecturecut.slides.slide_match.scan", side_effect=ValueError("PDF unavailable")), \
                patch("lecturecut.pipeline._transcribe", side_effect=lambda *a: shutil.copyfile(self.raw, a[2])) as cloud:
            process_video(settings, lambda *_: None, api_key="test", warning=warnings.append)
            cloud.assert_called_once()
        self.assertIn("PDF unavailable", warnings[0])
        self.assertEqual(self.slides.path.read_bytes(), before)
        self.assertEqual(len(ReviewSession(self.project).data["words"]), len(self.words))

    def batch_slide_item(self):
        from lecturecut.batch import plan_items
        from lecturecut.editing.preview import ReviewSession
        from lecturecut.pipeline import VideoSettings

        video = ReviewSession(self.project).source
        pdfs = [self.project.parent / deck.path for deck in self.slides.alignment.decks]
        settings = VideoSettings(video, video.parent / "batch", transcript_only=True, semantic=False)
        return plan_items([video], settings, pdfs=pdfs)[0]

    def test_batch_slide_scan_overlaps_and_survives_transcription_failure(self):
        from threading import Barrier

        item = self.batch_slide_item()
        both_started = Barrier(2, timeout=5)

        def scan(*args):
            both_started.wait()
            return self.slides.alignment

        def fail(*args):
            both_started.wait()
            raise RuntimeError("Transcription interrupted")

        with patch("lecturecut.slides.slide_match.scan", side_effect=scan), \
                patch("lecturecut.pipeline._transcribe", side_effect=fail), \
                self.assertRaisesRegex(RuntimeError, "Transcription interrupted"):
            item.process(lambda *_: None, "test")
        with patch("lecturecut.slides.slide_match.scan", side_effect=AssertionError("duplicate scan")), \
                patch("lecturecut.pipeline._transcribe", side_effect=lambda *a: shutil.copyfile(self.raw, a[2])):
            path = item.process(lambda *_: None, "test")
        self.assertTrue(path.with_name("explanations.json").is_file())

    def test_batch_retries_failed_scan_without_new_upload_or_key(self):
        item = self.batch_slide_item()
        with patch("lecturecut.slides.slide_match.scan", side_effect=ValueError("PDF unavailable")), \
                patch("lecturecut.pipeline._transcribe", side_effect=lambda *a: shutil.copyfile(self.raw, a[2])) as upload, \
                self.assertRaisesRegex(RuntimeError, "PDF unavailable"):
            item.process(lambda *_: None, "test")
        upload.assert_called_once()
        self.assertFalse(item.cloud_inputs)
        with patch("lecturecut.slides.slide_match.scan", return_value=self.slides.alignment), \
                patch("lecturecut.pipeline._transcribe", side_effect=AssertionError("duplicate upload")):
            path = item.process(lambda *_: None, None)
        self.assertTrue(path.with_name("explanations.json").is_file())

    def check_transcribe_slides(self, scanned):
        from PySide6.QtWidgets import QMessageBox
        from lecturecut.ui.new_video import NewVideoDialog
        from lecturecut.pipeline import process_video
        from lecturecut.ui.player import Player
        expected = self.slides.alignment
        if not scanned:
            self.slides.change(Alignment(expected.decks, (Visit(0, self.slides.duration, None),)))
        try:
            ui = Player(self.project, mpv_options={"vo": "null", "ao": "null"})
        except (OSError, ImportError) as exc:
            self.skipTest(f"libmpv unavailable: {exc}")
        original = self.slides.path.read_bytes()
        def import_saved(dialog):
            self.assertFalse(dialog.video_picker.isEnabled())
            self.assertFalse(dialog.folder_picker.isEnabled())
            dialog.transcript.setCurrentIndex(1)
            dialog.raw.setText(str(self.raw))
            settings = dialog.settings()
            self.assertFalse(settings.move_video)
            dialog.timeline = process_video(settings, lambda *_: None)
            return 1
        try:
            with patch.object(QMessageBox, "warning") as warn, patch.object(NewVideoDialog, "exec", import_saved), \
                    patch("lecturecut.slides.slide_match.scan", return_value=expected) as scan:
                ui.show()
                self.wait(lambda: ui._loading is None)
                ui.select_section(2)
                self.assertTrue(ui.explanations.transcribe.isVisible())
                ui.explanations.transcribe.click()
                self.wait(lambda: ui.matching is None)
                warn.assert_not_called()
                self.assertTrue(ui.explanations.ready)
                self.assertFalse(ui.slides_only)
                self.assertTrue(ui.session.source.is_file())
                self.assertEqual(scan.call_count, int(not scanned))
                if scanned:
                    self.assertEqual(self.slides.path.read_bytes(), original)
                self.assertTrue(ui.open_project(self.project))
                self.assertTrue(ui.explanations.ready)
        finally:
            ui.close()

    def test_match_preview_lock_split_review_reopen_and_undo(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from lecturecut.ui.explanation_panel import AssignDialog, BoundaryDialog
        from lecturecut.ui.player import Player
        try:
            ui = Player(self.project, mpv_options={"vo": "null", "ao": "null"})
        except (OSError, ImportError) as exc:
            self.skipTest(f"libmpv unavailable: {exc}")
        x = ui.explanations
        with patch.object(QMessageBox, "warning") as warn, \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            try:
                ui.show()
                self.wait(lambda: ui._loading is None)
                ui.section.button(2).click()
                self.assertTrue(x.link.isVisible())
                self.assertFalse(x.match.isEnabled())
                original = self.slides.path.read_bytes()
                with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.raw), "")):
                    x.link.click()
                self.assertTrue(x.match.isEnabled())
                x.match.click()
                self.assertFalse(ui.section.button(1).isEnabled())
                self.assertFalse(ui.open_project(self.project))
                self.wait(lambda: ui.matching is None)
                warn.assert_not_called()
                self.assertTrue(x.ready)
                self.assertTrue(ui.study.isVisible())
                ui.leave_study()
                self.assertTrue(x.notes.isVisible())
                self.assertFalse(x.notes.isEnabled())
                self.assertTrue(x.read.isEnabled())
                self.assertTrue(x.footer.isVisible())
                self.assertEqual(assigned(x.state.passages), [self.a]*4+[self.b]*9)
                x.review.click()
                self.wait(lambda: ui._loading is None)
                self.assertEqual(x.current, 1)
                self.assertEqual(x.displayed, self.b)
                self.assertIn("PDF 1", x.screen.text())
                self.assertIn("PDF 2", x.screen.text())
                x.listen.click()
                self.assertTrue(ui.original)
                self.assertTrue(ui.running)
                self.assertIsNotNone(ui.audition)
                x.listen.click()
                self.wait(lambda: ui._loading is None)
                self.assertIsNone(ui.audition)
                self.assertAlmostEqual(ui.source_position(), 5., delta=.12)

                def choose(dialog):
                    dialog.primary.setCurrentIndex(2)
                    dialog.links.item(2).setCheckState(Qt.Checked)
                    return 1

                with patch.object(AssignDialog, "exec", choose):
                    x.assign.click()
                self.assertEqual(x.state.passages[1].page, self.a)
                self.assertEqual(x.state.passages[1].related, (self.b,))
                self.assertTrue(x.state.passages[1].manual)
                x.match.click()
                self.wait(lambda: not x.job)
                self.assertEqual(x.state.passages[1].page, self.a)
                self.assertEqual(x.state.passages[1].related, (self.b,))
                self.assertTrue(x.state.passages[1].manual)
                x.go(1)
                self.wait(lambda: ui._loading is None)
                with patch.object(BoundaryDialog, "exec", lambda d: d.position.setValue(3) or 1):
                    x.split.click()
                self.wait(lambda: ui._loading is None)
                self.assertEqual([p.start for p in x.state.passages], [0, 4, 6, 9])
                self.assertTrue(x.state.passages[2].manual)
                self.assertEqual(x.current, 2)
                ui.section_history(False)
                self.assertEqual(len(x.state.passages), 3)
                ui.section_history(True)
                self.assertEqual(len(x.state.passages), 4)
                saved = x.state
                self.assertEqual(self.slides.path.read_bytes(), original)
                self.assertTrue(ui.open_project(self.project))
                self.wait(lambda: ui._loading is None)
                self.assertTrue(x.isVisible())
                self.assertEqual(x.state, saved)
                before = x.track.path.read_bytes()
                x.match.click()
                x.match.click()
                self.wait(lambda: ui.matching is None)
                self.assertEqual(x.track.path.read_bytes(), before)
                self.assertTrue(ui.section.button(1).isEnabled())
                ui.section.button(1).click()
                self.assertTrue(ui.slides.isVisible())
                self.assertFalse(x.footer.isVisible())
                ui.slides.edit(lambda: ui.slides.track.change(ui.slides.state.assign(1, self.b)))
                ui.select_section(2)
                self.assertTrue(x.track.stale)
                self.assertIn("Rematch", x.status.text())
                self.assertEqual(x.state, saved)
                warn.assert_not_called()
            finally:
                if x.job:
                    x.cancel()
                    x.job.wait(15000)
                    self.app.processEvents()
                ui.close()
                self.app.processEvents()

    def test_pdf_identity_cancellation_and_no_unconfirmed_overwrite(self):
        track = ExplanationTrack(self.slides, self.words)
        track.accept(match(track))
        before = track.path.read_bytes()

        def cancel(n, msg):
            if n >= 65:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            match(track, cancel)
        deck = self.slides.alignment.decks[0]
        (self.slides.folder / deck.path).write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "missing or changed"):
            match(track)
        self.assertEqual(track.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

"""Offline tests for slide identity, visual matching, and desktop corrections."""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from media import save_json
from preview import ReviewSession
from slides import Alignment, Deck, Page, SlideTrack, Visit, at, create_project, render_page

DESKTOP = all(importlib.util.find_spec(m) for m in ("PySide6", "cv2", "pypdfium2"))


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.source = dict(fps="10", frames=100, sha256="test")
        self.decks = (Deck("one.pdf", "one", 10, 4, 9), Deck("two.pdf", "two", 12, 1, 12))
        self.a, self.b = Page("one", 5), Page("two", 5)
        self.auto = (Visit(0, 3, self.a, .9), Visit(3, 5, self.b, .8), Visit(5, 10, self.a, .9))
        self.data = Alignment(self.decks, self.auto, scanned=True)

    def test_partial_decks_and_independent_visits(self):
        self.data.validate(10)
        self.assertEqual(self.auto[at(self.auto, 3)].page, self.b)
        self.assertEqual(self.auto[at(self.auto, 3 - 1e-12)].page, self.b)
        self.assertEqual(self.auto[at(self.auto, 10)].page, self.a)
        self.assertEqual(self.data.configure(self.decks[::-1]).visits, self.auto)
        removed = self.data.configure(self.decks[1:])
        self.assertEqual([x.page for x in removed.visits], [None, self.b, None])
        with self.assertRaises(ValueError):
            self.data.assign(1, Page("one", 1)).validate(10)
        with self.assertRaises(ValueError):
            self.data.configure(self.decks * 2).validate(10)
        with self.assertRaises(ValueError):
            self.data.configure(self.decks, (.4, 0., .3, 1.)).validate(10)

    def test_lock_across_rescan_and_missing_deck(self):
        assigned = self.data.assign(2., self.b).assign(4., None, whole=True)
        self.assertEqual([x.start for x in assigned.visits], [0, 2, 3, 5])
        rescanned = assigned.matched([Visit(0, 2.8, self.a), Visit(2.8, 10, self.a)])
        self.assertEqual(assigned.visits[1:3], rescanned.visits[1:3])
        self.assertEqual(rescanned.visits[-1], Visit(5, 10, self.a))
        with self.assertRaisesRegex(ValueError, "confirmed"):
            assigned.configure(self.decks[:1])
        assigned.unlock(2).configure(self.decks[:1]).validate(10)

    def test_pre_scan_markers_stop_at_next_change(self):
        manual = Alignment(self.decks, (Visit(0, 10, None),))
        manual = manual.assign(0, self.b).assign(1, None).assign(4, self.a)
        first = manual.matched(self.auto)
        first.validate(10)
        self.assertEqual([(v.start, v.end, v.page, v.manual) for v in first.visits],
                         [(0, 1, self.b, True), (1, 3, None, True), (3, 4, self.b, False),
                          (4, 5, self.a, True), (5, 10, self.a, False)])
        self.assertEqual(first.matched(self.auto), first)

    def test_save_undo_reopen_and_external_change(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "project.json"
            track = SlideTrack(project, self.source)
            track.change(self.data)
            track.change(self.data.assign(1.7, self.b))
            persisted = track.alignment
            track.history()
            self.assertEqual(track.alignment, self.data)
            track.history(redo=True)
            self.assertEqual(SlideTrack(project, self.source).alignment, persisted)
            self.assertFalse(project.exists())
            with self.assertRaises(ValueError):
                SlideTrack(project, dict(self.source, sha256="different"))
            track.path.write_bytes(track.path.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "changed"):
                track.history()
            self.assertEqual(track.alignment, persisted)

    def test_invalid_times_rejected(self):
        for visits in ((Visit(1, 10, None),), (Visit(0, 11, None),),
                       (Visit(0, 4, self.a), Visit(3, 10, self.b)),
                       (Visit(0, 10, self.a, float("nan")),)):
            with self.assertRaises(ValueError):
                replace(self.data, visits=visits).validate(10)


def make_pdf(path, seeds):
    from PySide6.QtCore import QMarginsF, QSizeF
    from PySide6.QtGui import QPageSize, QPainter, QPdfWriter, QColor
    import random

    pdf = QPdfWriter(str(path))
    pdf.setPageSize(QPageSize(QSizeF(160, 120), QPageSize.Millimeter))
    pdf.setPageMargins(QMarginsF(0, 0, 0, 0))
    p = QPainter(pdf)
    for i, seed in enumerate(seeds):
        if i:
            pdf.newPage()
        p.setWindow(0, 0, 640, 480)
        rng = random.Random(abs(seed))
        p.fillRect(0, 0, 640, 480, QColor("white"))
        p.fillRect(0, 0, 640, 30, QColor("#333333"))
        for _ in range(70):
            p.fillRect(rng.randrange(20, 520), rng.randrange(60, 390),
                       rng.randrange(10, 90), rng.randrange(4, 29), QColor("#142638"))
        if seed < 0:
            p.fillRect(180, 424, 26, 28, QColor("black"))
    p.end()


@unittest.skipUnless(DESKTOP and shutil.which("ffmpeg"), "Requires desktop dependencies and FFmpeg")
class VisualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        cls.temp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.temp.name)
        cls.one, cls.two = cls.folder / "first.pdf", cls.folder / "second.pdf"
        make_pdf(cls.one, [12, 14, -14, 17])
        make_pdf(cls.two, [5, 13, 30])
        import cv2 as cv
        import numpy as np
        cls.video = cls.folder / "example video.mp4"
        cls.order = [(cls.one, 2), (cls.one, 3), (cls.two, 3), (cls.two, 1), (cls.one, 2)]
        frames = []
        for path, number in cls.order:
            slide = render_page(path, number, 576, gray=True)
            frame = cv.copyMakeBorder(cv.resize(slide, (576, 432)), 0, 0, 96, 96, cv.BORDER_CONSTANT)
            frame[4:70, 650:750] = 90
            frames.extend([frame]*4)
        frames.extend([np.zeros_like(frame)]*4)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "768x432",
                        "-r", "4", "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cls.video)],
                       check=True, input=b"".join(frame.tobytes() for frame in frames))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.project = create_project(self.video, [self.one, self.two], self.folder / self._testMethodName)
        self.session = ReviewSession(self.project)
        self.track = SlideTrack(self.project, self.session.data["source"])
        self.a, self.b = self.track.alignment.decks
        self.expected = [Page(self.a.id if path == self.one else self.b.id, n) for path, n in self.order]

    def test_real_decode_two_pdfs_ranges_skip_return_build_and_no_slide(self):
        from slide_match import scan
        self.track.change(self.track.alignment.configure([replace(self.a, first=2, last=3), self.b]))
        messages = []
        result = scan(self.video, 0, self.track, lambda n, _: messages.append(n))
        self.assertEqual([v.page for v in result.visits], self.expected + [None])
        self.assertEqual([v.start for v in result.visits], [0, 1, 2, 3, 4, 5])
        self.assertTrue(result.visits[-1].review)
        self.assertEqual(messages, sorted(messages))
        self.assertEqual(messages[-1], 100)
        self.assertFalse(self.track.alignment.scanned)

    def test_missing_slide_common_header_and_duplicate_decks(self):
        from slide_match import Index, video_frames
        frame = next(video_frames(self.video, 0, still=.1))
        limited = replace(self.a, first=1, last=1)
        idx = Index(self.track.folder, self.track.alignment.configure([limited]), lambda *_: None)
        self.assertIsNone(idx.match(frame).page)
        # A second PDF has many identical pages. Keep the current deck and ask for review.
        duplicate = self.folder / "duplicate.pdf"
        make_pdf(duplicate, [14] * 11 + [99])
        deck = Deck.read(duplicate, self.track.folder)
        idx = Index(self.track.folder, self.track.alignment.configure([self.a, deck]), lambda *_: None)
        prior = Page(deck.id, 11)
        result = idx.match(frame, previous=prior)
        self.assertEqual(result.page, prior)
        self.assertEqual(result.review, "Similar pages")

    def test_tiny_change_and_audio_tail(self):
        from slide_match import Index, detect, _signature
        import cv2 as cv
        idx = Index(self.track.folder, self.track.alignment.configure([replace(self.a, first=2, last=3)],
                    (0., 0., 1., 1.)), lambda *_: None)
        base = idx.images[0]
        changed = base.copy()
        changed[261:267, 155:161] = 0
        idx.images[1] = changed
        idx.signatures[1] = _signature(changed)
        a, b = [cv.resize(page, (768, 432), interpolation=cv.INTER_NEAREST) for page in (base, changed)]
        visits = detect(idx, [a]*3 + [b]*3 + [a]*2, 4, lambda *_: None)
        self.assertEqual([v.start for v in visits], [0, .75, 1.5, 2.])
        self.assertEqual([v.page for v in visits], self.expected[:2] + [self.expected[0], None])
        self.assertTrue(visits[-1].review)

    def test_partial_animation_and_one_frame_flicker(self):
        from slide_match import Index, detect
        import cv2 as cv
        import numpy as np
        idx = Index(self.track.folder, self.track.alignment.configure([replace(self.a, first=2, last=3)],
                    (0., 0., 1., 1.)), lambda *_: None)
        base = idx.images[0].copy()
        build = base.copy()
        for x in (45, 130, 215, 300):
            cv.rectangle(build, (x, 84), (x+51, 151), 120, -1)
        # Emulate a PDF combining four overlays as the professor reveals the first one.
        from slide_match import _signature
        idx.images[1] = build
        idx.signatures[1] = _signature(build)
        partial = base.copy()
        partial[:, :119] = build[:, :119]
        result = idx.match(partial)
        self.assertEqual((result.page, result.review), (self.expected[1], "Partial build"))
        frames = [base, base, np.zeros_like(base), base, partial, partial, base, base]
        visits = detect(idx, frames, 2, lambda *_: None)
        self.assertEqual([v.start for v in visits], [0, 1, 1.5])
        self.assertEqual([v.page for v in visits], [self.expected[0], self.expected[1], self.expected[0]])

    def test_area_manual_relink_and_rescan_guard(self):
        from slide_match import Index, scan
        from slide_setup import AreaDialog
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        import numpy as np
        deck = replace(self.a, first=2, last=2)
        crop = (.2, .3, .7, .8)
        index = Index(self.track.folder, self.track.alignment.configure([deck], crop), lambda *_: None)
        frame = np.zeros((800, 1000), np.uint8)
        import cv2 as cv
        frame[240:640,200:700] = cv.resize(render_page(self.one, 2, 580, True), (500,400))
        self.assertEqual(index.match(frame).page, self.expected[0])
        dialog = AreaDialog(None, self.video, 0, 0, ())
        QTest.mousePress(dialog.area, Qt.LeftButton, pos=QPoint(671, 431))
        QTest.mouseRelease(dialog.area, Qt.LeftButton, pos=QPoint(96, 0))
        dialog.choose()
        self.assertEqual(dialog.crop, (.125, 0., .875, 1.))
        dialog.deleteLater()
        copy = self.folder / "moved.pdf"
        shutil.copyfile(self.one, copy)
        new = Deck.read(copy, self.track.folder)
        self.assertEqual(new.id, self.a.id)
        self.track.change(self.track.alignment.configure([new, self.b]))
        copy.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            scan(self.video, 0, self.track)
        self.assertFalse(self.track.alignment.scanned)

    def test_cancel_during_decode_leaves_alignment_untouched(self):
        from slide_match import scan
        before = self.track.path.read_bytes()

        def cancel(n, msg):
            if n >= 12:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            scan(self.video, 0, self.track, cancel)
        self.assertEqual(before, self.track.path.read_bytes())

    @unittest.skipUnless(importlib.util.find_spec("mpv"), "Requires libmpv")
    def test_player_scan_sync_preview_manual_history_and_reopen(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QMessageBox
        from player import Player
        try:
            ui = Player(self.project, mpv_options={"vo": "null", "ao": "null"})
        except (OSError, ImportError) as exc:
            self.skipTest(f"libmpv unavailable: {exc}")

        def wait(predicate):
            limit = time.monotonic() + 10
            while time.monotonic() < limit:
                self.app.processEvents()
                if predicate():
                    return
                # Let the Python matching thread run even on a busy test machine.
                time.sleep(.01)
            self.fail("Player did not reach expected state")

        s = ui.slides
        with patch.object(QMessageBox, "warning") as warn:
            try:
                ui.show()
                self.assertTrue(ui.slides_only)
                self.assertTrue(s.isVisible())
                self.assertIsNone(s.displayed)
                self.assertEqual(s.page.maximum(), self.a.count)
                s.focus_number()
                QTest.keyClicks(s.page, "3")
                QTest.keyClick(s.page, Qt.Key_Return)
                self.assertEqual(s.displayed, self.expected[1])
                s.resume()
                self.assertIsNone(s.displayed)
                before = s.track.path.read_bytes()
                s.match.click()
                s.match.click()
                wait(lambda: not s.job)
                self.assertEqual(s.track.path.read_bytes(), before)
                s.match.click()
                wait(lambda: not s.job)
                warn.assert_not_called()
                self.assertEqual([v.page for v in s.state.visits], self.expected + [None])
                s.go(2)
                wait(lambda: ui._loading is None)
                self.assertEqual(s.displayed, self.expected[2])
                s.prev.click()
                self.assertFalse(s.follow.isChecked())
                self.assertEqual(s.displayed, Page(self.b.id, 2))
                s.confirm.click()
                self.assertEqual(s.state.visits[2].page, Page(self.b.id, 2))
                self.assertTrue(s.state.visits[2].manual)
                s.back.click()
                self.assertEqual(s.state.visits[2].page, self.expected[2])
                s.forward.click()
                self.assertTrue(ui.open_project(self.project))
                ui.seek(2.3)
                wait(lambda: ui._loading is None)
                self.assertEqual(s.displayed, Page(self.b.id, 2))
                s.next_review()
                wait(lambda: ui._loading is None)
                self.assertEqual(s.current, 3)
                s.go(5)
                wait(lambda: ui._loading is None)
                self.assertIsNone(s.displayed)
                self.assertTrue(s.image.page.isNull())
                s.next.click()
                self.assertEqual(s.displayed.number, 1)

                # The same sidecar applies to an existing edited video. An entirely
                # removed visit is still reachable and opens on the original clock.
                timeline = self.project.with_name("timeline.json")
                data = dict(version=1, source=self.session.data["source"],
                            words=[dict(text="Hi.", start=.1, end=.5)],
                            cuts=[dict(id="cut", start_frame=4, end_frame=8, enabled=True, reason="silence")])
                save_json(timeline, data)
                self.assertTrue(ui.open_project(timeline))
                self.assertFalse(ui.slides_only)
                s.go(2)
                wait(lambda: ui._loading is None)
                self.assertFalse(ui.original)
                self.assertAlmostEqual(ui.position, 1., delta=.06)
                self.assertEqual(s.displayed, Page(self.b.id, 2))
                s.go(1)
                wait(lambda: ui._loading is None)
                self.assertTrue(ui.original)
                self.assertEqual(s.displayed, self.expected[1])
                save_json(timeline, dict(data, settings=dict(silence_speed=2)))
                self.assertTrue(ui.open_project(timeline))
                s.go(2)
                wait(lambda: ui._loading is None)
                self.assertFalse(ui.original)
                self.assertAlmostEqual(ui.position, 1.5, delta=.06)
                self.assertEqual(s.displayed, Page(self.b.id, 2))
                warn.assert_not_called()
            finally:
                if s.job:
                    s.cancel()
                    s.job.wait(10000)
                    self.app.processEvents()
                ui.close()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()

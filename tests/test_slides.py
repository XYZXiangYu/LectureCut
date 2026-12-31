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

from lecturecut.media import save_json
from lecturecut.editing.preview import ReviewSession
from lecturecut.slides.slides import Alignment, Deck, Page, SlideTrack, Visit, at, create_project, render_page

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

    def test_new_slide_project_files_video_by_default(self):
        from lecturecut.ui.slide_setup import NewSlidesDialog
        video = self.project.parent / "lecture.mp4"
        shutil.copyfile(self.video, video)
        dialog = NewSlidesDialog(None, video)
        dialog.paths = [str(self.one)]
        self.assertTrue(dialog.move_video.isChecked())
        dialog.create()
        session = ReviewSession(dialog.project)
        self.assertFalse(video.exists())
        self.assertEqual(session.source, dialog.project.parent / video.name)
        self.assertEqual(session.data["source"]["path"], video.name)
        self.assertTrue(self.one.exists())

    def test_slide_cache_skips_obsolete_requests_and_reuses_full_pages(self):
        from threading import Event
        from PySide6.QtGui import QImage
        from lecturecut.ui.slide_panel import PageCache, PageView

        view = PageView()
        cache = view.cache = PageCache(view)
        release = Event()
        rendered = []
        shown = []

        def render(path, number, size):
            rendered.append((number, size))
            if number == 1:
                release.wait(5)
            image = QImage(number * 10, 10, QImage.Format_RGB32)
            image.fill(0)
            return image

        view.available.connect(lambda ok: shown.append(view.page.width()) if ok else None)
        with patch("lecturecut.ui.slide_panel.page_image", side_effect=render):
            try:
                view.render(self.one, 1)
                view.render(self.one, 2)
                view.render(self.one, 3, (4,))
                release.set()
                deadline = time.monotonic() + 5
                while cache.active and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.005)
                self.assertIsNone(cache.active)
                self.assertEqual(shown, [30, 30])
                self.assertNotIn((2, cache.preview), rendered)
                self.assertIn((4, cache.full), rendered)
                view.render(self.one, 4)
                self.assertEqual(view.page.width(), 40)
                view.render(self.one, 3)
                self.assertEqual(view.page.width(), 30)
                self.assertIsNone(cache.active)
                self.assertEqual(rendered.count((3, cache.full)), 1)
            finally:
                release.set()
                cache.pool.waitForDone()

    def test_opt_out_and_manually_file_video(self):
        from lecturecut.ui.slide_setup import NewSlidesDialog
        video = self.project.parent / "lecture..mp4"
        shutil.copyfile(self.video, video)
        dialog = NewSlidesDialog(None, video)
        dialog.paths = [str(self.one)]
        dialog.move_video.setChecked(False)
        dialog.create()
        self.assertEqual(ReviewSession(dialog.project).source, video)
        original = dialog.project.read_bytes()
        local = video.rename(dialog.project.parent / video.name)
        self.assertEqual(ReviewSession(dialog.project).source, local)
        local = local.rename(local.with_name("lecture.mp4"))
        self.assertEqual(ReviewSession(dialog.project).source, local)
        self.assertEqual(dialog.project.read_bytes(), original)
        local.write_bytes(b"wrong recording")
        with self.assertRaisesRegex(ValueError, "missing or changed"):
            ReviewSession(dialog.project)

    def test_real_decode_two_pdfs_ranges_skip_return_build_and_no_slide(self):
        from lecturecut.slides.slide_match import scan
        self.track.change(self.track.alignment.configure([replace(self.a, first=2, last=3), self.b]))
        messages = []
        result = scan(self.video, 0, self.track, lambda n, _: messages.append(n))
        self.assertEqual([v.page for v in result.visits], self.expected + [None])
        self.assertEqual([v.start for v in result.visits], [0, 1, 2, 3, 4, 5])
        self.assertTrue(result.visits[-1].review)
        self.assertEqual(messages, sorted(messages))
        self.assertEqual(messages[-1], 100)
        self.assertFalse(self.track.alignment.scanned)

    def test_batch_runs_all_workflows_and_reuses_finished_slide_stages(self):
        from lecturecut.batch import plan_items, run_batch
        from lecturecut.media import probe
        from lecturecut.pipeline import VideoSettings, _finish_transcript, output_options
        from lecturecut.slides.explanations import ExplanationTrack

        root = self.project.parent
        video, raw = root / "lecture.mp4", root / "words.json"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.video), "-f", "lavfi",
                        "-i", "anullsrc=r=16000:cl=mono", "-shortest", "-c:v", "copy", "-c:a", "aac",
                        str(video)], check=True)
        save_json(raw, dict(words=[dict(text="Example.", start=.1, end=.5),
                                   dict(text="Next.", start=2.2, end=2.6)]))
        edit = VideoSettings(video, root / "edit", raw=raw, semantic=False, render=True,
                             embed_subtitles=True, burn_subtitles=True)
        transcript = VideoSettings(video, root / "text", raw=raw, semantic=False, transcript_only=True)
        slides = replace(transcript, folder=root / "match", raw=None)
        items = (plan_items([video], edit) + plan_items([video], transcript) +
                 plan_items([video], slides, pdfs=[self.one, self.two]))
        events = []
        stopped = False

        def finish(*args):
            nonlocal stopped
            project = _finish_transcript(*args)
            stopped = project.parent == slides.folder
            return project

        def run():
            run_batch(items, lambda *_: None, lambda *event: events.append(event), lambda: stopped, api_key="test")

        with patch("lecturecut.editing.edit.speech_intervals", return_value=[[0, 1], [2, 3]]), \
                patch("lecturecut.pipeline._transcribe", side_effect=lambda *a: shutil.copyfile(raw, a[2])) as upload, \
                patch("lecturecut.pipeline._finish_transcript", side_effect=finish):
            run()
            self.assertEqual(events, [(0, "Done"), (1, "Done"), (2, "Stopped")], items)
            upload.assert_called_once()
        self.assertTrue(video.is_file())
        options = output_options(ReviewSession(items[0].result).data)
        self.assertTrue(options["embed_subtitles"])
        self.assertTrue(options["burn_subtitles"])
        self.assertEqual(probe(edit.folder / "edited.mp4")["streams"][2]["codec_name"], "mov_text")
        self.assertTrue((transcript.folder / "transcript.txt").is_file())
        stopped = False
        with patch("lecturecut.slides.slide_match.scan", side_effect=AssertionError("second scan")), \
                patch("lecturecut.pipeline._transcribe", side_effect=AssertionError("second upload")):
            run()
        self.assertEqual(events[-1], (2, "Done"), items[-1].detail)
        session = ReviewSession(items[-1].result)
        track = SlideTrack(session.path, session.data["source"])
        self.assertEqual([v.page for v in track.alignment.visits], self.expected + [None])
        self.assertTrue(ExplanationTrack(track, session.data["words"]).alignment.passages)

    def test_missing_slide_common_header_and_duplicate_decks(self):
        from lecturecut.slides.slide_match import Index, video_frames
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

    def test_look_ahead_only_extends_stable_additive_reveals(self):
        import numpy as np
        from lecturecut.slides.slide_match import detect, Match, LOOK_AHEAD, RATE
        first, second = self.expected[:2]
        blank = np.full((288, 384), 255, np.uint8)
        early = blank.copy()
        early[90:140, 40:150] = 0
        later = early.copy()
        later[170:215, 190:270] = 0
        different = np.fliplr(early).copy()

        class FakeIndex:
            crop = ()

            def match(self, frame, *_):
                self.last_image = frame
                if frame is later:
                    return Match(second, .95)
                if frame is blank:
                    return Match(None, 0, "No clear slide")
                return Match(first, .65, "Similar pages")

        def scan(frames):
            return detect(FakeIndex(), frames, len(frames)/RATE, lambda *_: None)

        result = scan([early]*8 + [later]*4)
        self.assertEqual((result[0].page, result[0].end, result[0].review),
                         (second, 2, "Look-ahead build"))
        self.assertEqual(scan([different]*8 + [later]*4)[0].page, first)
        self.assertEqual(scan([early]*4 + [different]*4 + [later]*4)[0].page, first)
        self.assertIsNone(scan([blank]*8 + [later]*4)[0].page)
        self.assertEqual(scan([early]*8 + [later])[0].page, first)
        self.assertEqual(scan([early]*(LOOK_AHEAD*RATE+1) + [later]*4)[0].page, first)
        locked = replace(self.track.alignment, scanned=True,
                         visits=(Visit(0, 1, first, manual=True), Visit(1, 3, None)))
        self.assertEqual(locked.matched(result).visits[0], locked.visits[0])

    def test_opening_build_needs_unique_revealed_text(self):
        from lecturecut.slides.slide_match import Index
        import numpy as np
        frame = np.full((288, 384), 255, np.uint8)
        frame[70:80, 20:200:2] = 0
        page = frame.copy()
        page[95:210, 20:300:4] = 0
        other = np.fliplr(page).copy()
        alignment = self.track.alignment.configure([replace(self.a, last=2)], (0., 0., 1., 1.))
        with patch("lecturecut.slides.slide_match.render_page", side_effect=[page, other]):
            idx = Index(self.track.folder, alignment, lambda *_: None)
        scores = np.array([.52, .6])
        self.assertEqual(idx._opening_build(frame, scores).page.number, 1)
        idx.images[1][:90] = page[:90]
        self.assertIsNone(idx._opening_build(frame, scores))
        self.assertIsNone(idx._opening_build(np.full_like(frame, 255), scores))

    def test_shared_navigation_bar_cannot_outvote_matching_diagram(self):
        import numpy as np
        from lecturecut.slides.slide_match import Index
        # The PDF lacks the dark title strip shown in the recording.
        recorded = np.full((288, 384), 255, np.uint8)
        recorded[:36] = 0
        recorded[8:24, ::4] = 255
        recorded[112:198:14, 80:190] = 40
        recorded[148:174, 245:270] = 40
        wrong = recorded.copy()
        wrong[80:] = 255
        wrong[150:185, 55:95] = 80
        correct = recorded.copy()
        correct[:36] = 255
        alignment = self.track.alignment.configure([replace(self.a, last=2)], (0., 0., 1., 1.))
        with patch("lecturecut.slides.slide_match.render_page", side_effect=[wrong, correct]):
            idx = Index(self.track.folder, alignment, lambda *_: None)
        scores, _ = idx._rank(recorded)
        self.assertGreater(scores[0], scores[1])
        hit = idx.match(recorded)
        self.assertEqual(hit.page, Page(self.a.id, 2))
        self.assertTrue(hit.review)

    def test_tiny_change_and_audio_tail(self):
        from lecturecut.slides.slide_match import Index, detect, _signature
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
        from lecturecut.slides.slide_match import Index, detect
        import cv2 as cv
        import numpy as np
        idx = Index(self.track.folder, self.track.alignment.configure([replace(self.a, first=2, last=3)],
                    (0., 0., 1., 1.)), lambda *_: None)
        base = idx.images[0].copy()
        build = base.copy()
        for x in (45, 130, 215, 300):
            cv.rectangle(build, (x, 84), (x+51, 151), 120, -1)
        # Emulate a PDF combining four overlays as the professor reveals the first one.
        from lecturecut.slides.slide_match import _signature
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
        from lecturecut.slides.slide_match import Index, scan
        from lecturecut.ui.slide_setup import AreaDialog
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
        from lecturecut.slides.slide_match import scan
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
        from lecturecut.ui.player import Player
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
                wait(lambda: s.confirm.isEnabled())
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

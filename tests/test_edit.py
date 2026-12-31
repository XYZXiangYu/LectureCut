"""Offline tests for subtitle constraints, source-time editing and rendering."""

import json
import shutil
import subprocess
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from lecturecut.editing import edit
from lecturecut.media import probe, save_json, video_info
from lecturecut.editing.render import RATE, joined_audio
from lecturecut.subtitles.subtitle_builder import WordTiming, group_words_into_cues, parse_timestamp
from lecturecut.editing.timeline import Keep, correct_words, keep_segments, remap_words, silence_cuts


def cut(start, end, name="c1", enabled=True):
    return dict(id=name, start_frame=start, end_frame=end, reason="silence", enabled=enabled)


class SubtitleTests(unittest.TestCase):
    def test_validate_times(self):
        for value in ("badms", "03:abc:12", "nan", float("inf"), {"nanos": "abc"}):
            self.assertIsNone(parse_timestamp(value))
        with self.assertRaises(ValueError):
            group_words_into_cues([WordTiming("bad", 1, .2)])

    def test_width_includes_labels_and_break_positions(self):
        words = [WordTiming(t, i * .4, (i+1) * .4, "A") for i, t in
                 enumerate(["these", "three", "words", "cannot", "fit"])]
        cues = group_words_into_cues(words, max_chars_per_line=10, include_speakers=True)
        self.assertGreater(len(cues), 1)
        for c in cues:
            self.assertLessEqual(len(c.text.splitlines()), 2)
            self.assertTrue(all(len(line) <= 10 for line in c.text.splitlines()))
            self.assertTrue(c.text.startswith("[A]"))

    def test_clamp_and_extend_without_overlaps(self):
        words = [WordTiming("Why?", 0, 12.4), WordTiming("Yes.", 13, 13.01),
                 WordTiming("OK", 15, 15.1)]
        cues = group_words_into_cues(words, media_duration=15.4)
        self.assertEqual([(c.start, c.end) for c in cues], [(0, 5), (13, 13.8), (14.88, 15.4)])
        dense = group_words_into_cues([WordTiming("one", 0, .6), WordTiming("two", .5, 1)],
                                      max_words=1)
        self.assertLessEqual(dense[0].end + .06, dense[1].start)


class TimelineTests(unittest.TestCase):
    def test_silence_protects_vad_and_unconfirmed_words(self):
        words = [WordTiming("test", 0, .5), WordTiming("quiet", 4, 4.5)]
        speech = [[0, 1], [2, 2.5]]
        cuts = silence_cuts(words, speech, 125, Fraction(25), 1., .18)
        self.assertEqual(cuts, [cut(30, 45, "cut_0001"), cut(67, 95, "cut_0002")])
        self.assertEqual(silence_cuts(words, speech, 125, Fraction(25), 2., .18), [])
        with self.assertRaises(ValueError):
            silence_cuts(words, [], 125, Fraction(25), 1., .18)

    def test_repairs_long_and_collapsed_words_without_mutating_original(self):
        words = [WordTiming("why", .1, 12.5), WordTiming("a", 13, 13), WordTiming("b", 13, 13.5)]
        ws, stats = correct_words(words, [[0, .7], [3, 5], [12.5, 14]], 14, -.1)
        self.assertEqual(ws[0], WordTiming("why", 0, .7))
        self.assertEqual(stats["shortened"], 1)
        self.assertEqual(stats["collapsed"], 1)
        self.assertEqual(ws[1].end, ws[2].start)
        self.assertLess(ws[1].start, ws[1].end)
        self.assertEqual(words[0].end, 12.5)
        with self.assertRaises(ValueError):
            correct_words(words, [[0, 1]], 5)

    def test_merge_and_map_intersections(self):
        cuts = [cut(30, 60), cut(20, 40, "c2"), cut(60, 70, "c3"), cut(0, 5, "c4", False)]
        keeps = keep_segments(100, cuts)
        self.assertEqual(keeps, [Keep(0, 20, 0), Keep(70, 100, 20)])
        words = [WordTiming("a", 1, 3), WordTiming("b", 3, 5), WordTiming("c", 6, 8),
                 WordTiming("d", 8, 9)]
        self.assertEqual(remap_words(words, keeps, Fraction(10)),
                         [WordTiming("a", 1, 2), WordTiming("c", 2, 3), WordTiming("d", 3, 4)])
        self.assertEqual(remap_words([WordTiming("span", 1, 8)], keeps, Fraction(10)),
                         [WordTiming("span", 1, 3)])

    def test_invalid_cut_rejected(self):
        for cuts in ([cut(-1, 1)], [cut(0, 11)], [cut(0, 10)], [cut(0, 1), cut(2, 3)],
                     [cut(1, 2, enabled="no")]):
            with self.assertRaises(ValueError):
                keep_segments(10, cuts)

    def test_reversibility_and_invalid_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "timeline.json"
            data = dict(version=1, source=dict(frames=100, fps="25"), cuts=[cut(5, 30)])
            save_json(path, data)
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                edit.change_cuts(path, data, ["c1", "unknown"], False)
            self.assertEqual(path.read_bytes(), before)
            edit.change_cuts(path, data, ["c1"], False)
            self.assertEqual(keep_segments(100, edit.load_timeline(path)["cuts"]), [Keep(0, 100, 0)])
            edit.change_cuts(path, data, ["c1"], True)
            self.assertEqual(path.read_bytes(), before)

    def test_fractional_frame_audio_carries_rounding(self):
        fps = Fraction(30000, 1001)
        with tempfile.TemporaryDirectory() as tmp:
            pcm = Path(tmp) / "test.f32"
            pcm.write_bytes(bytes(4 * RATE * 10))
            keeps = [Keep(2*i, 2*i+1, i) for i in range(125)]
            samples = sum(len(b) for b in joined_audio(pcm, 1, fps, keeps)) // 4
            self.assertEqual(samples, round(125 * RATE / fps))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class RenderTest(unittest.TestCase):
    def assert_embedded_cues(self, folder):
        video = folder / "edited.mp4"
        tracks = [s for s in probe(video)["streams"] if s["codec_type"] == "subtitle"]
        self.assertEqual([s["codec_name"] for s in tracks], ["mov_text"])
        self.assertFalse(tracks[0]["disposition"]["forced"])
        extracted = subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:s:0", "-f", "srt", "pipe:1"],
            encoding="utf-8",
        )
        self.assertEqual(extracted.strip(), (folder / "edited.srt").read_text(encoding="utf-8").strip())

    def test_burn_on_edited_clock_with_and_without_selectable_track(self):
        import numpy as np

        with tempfile.TemporaryDirectory(prefix="Lecture's notes, [1] ") as tmp:
            folder = Path(tmp)
            source = folder / "source.mp4"
            path = folder / "timeline.json"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=480x270:r=10:d=6",
                "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=6", "-c:v", "libx264",
                "-c:a", "aac", str(source),
            ], check=True)
            save_json(path, dict(version=1, source=dict(video_info(source), path=source.name),
                                 cuts=[cut(20, 40)], words=[
                                     dict(text="First.", start=.5, end=1.3),
                                     dict(text="Removed.", start=2.2, end=3.0),
                                     dict(text="After.", start=4.5, end=5.3),
                                 ]))
            for embed in (False, True):
                args = ["render", str(path), "--burn-subtitles"]
                if embed:
                    args.append("--embed-subtitles")
                self.assertEqual(edit.main(args), 0)
                target = folder / "edited.mp4"
                if embed:
                    self.assert_embedded_cues(folder)
                else:
                    self.assertEqual([s["codec_type"] for s in probe(target)["streams"]], ["video", "audio"])
                self.assertNotIn("Removed.", target.with_suffix(".srt").read_text(encoding="utf-8"))
                self.assertTrue(target.with_suffix(".vtt").is_file())
                # Decode only video pixels. The two-second cut moves the last cue to 2.5s.
                pixels = subprocess.check_output([
                    "ffmpeg", "-v", "error", "-i", str(target), "-map", "0:v:0",
                    "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
                ])
                frames = np.frombuffer(pixels, dtype=np.uint8).reshape(40, 270, 480)
                visible = np.count_nonzero(frames > 160, axis=(1, 2)) > 10
                self.assertEqual(np.flatnonzero(visible).tolist(), [*range(5, 13), *range(25, 33)])

    def test_render_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            video = folder / "test video.mp4"
            raw = folder / "raw.json"
            path = folder / "timeline.json"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30000/1001:d=4",
                "-f", "lavfi", "-i", "sine=frequency=600:duration=4", "-c:v", "libx264",
                "-c:a", "aac", str(video),
            ], check=True)
            raw.write_text(json.dumps({"words": [
                {"word": "Café.", "start": .1, "end": .9},
                {"word": "Last.", "start": 3.1, "end": 3.9}]}))
            with patch("lecturecut.editing.edit.speech_intervals", return_value=[[0, 1], [3, 4]]):
                self.assertEqual(edit.main(["analyze", str(video), "--from-json", str(raw),
                                           "--out-dir", tmp, "--render"]), 0)
            streams = probe(folder / "edited.mp4")["streams"]
            self.assertEqual([s["codec_type"] for s in streams], ["video", "audio"])
            self.assertEqual(int(streams[0]["nb_frames"]), 72)
            self.assertAlmostEqual(float(streams[1]["duration"]), 72 * 1001 / 30000, delta=.025)
            original = (folder / "edited.srt").read_text(encoding="utf-8")
            self.assertIn("00:00:01,498", original)
            self.assertTrue((folder / "edited.vtt").read_text(encoding="utf-8").startswith("WEBVTT"))
            with patch("lecturecut.editing.edit.speech_intervals", return_value=[[0, 1], [3, 4]]):
                self.assertEqual(edit.main(["analyze", str(video), "--from-json", str(raw),
                                           "--out-dir", tmp, "--replace-timeline", "--silence-speed", "4",
                                           "--render", "--embed-subtitles"]), 0)
            streams = probe(folder / "edited.mp4")["streams"]
            self.assertEqual(int(streams[0]["nb_frames"]), 84)
            self.assertAlmostEqual(float(streams[1]["duration"]), 84 * 1001 / 30000, delta=.025)
            self.assertIn("00:00:01,899", (folder / "edited.srt").read_text(encoding="utf-8"))
            self.assertIn("00:00:01.899", (folder / "edited.vtt").read_text(encoding="utf-8"))
            self.assert_embedded_cues(folder)
            self.assertEqual(edit.main(["restore", str(path), "cut_0001"]), 0)
            self.assertEqual(edit.main(["render", str(path), "--embed-subtitles"]), 0)
            self.assertEqual(int(probe(folder / "edited.mp4")["streams"][0]["nb_frames"]), 120)
            self.assertIn("00:00:03,100", (folder / "edited.srt").read_text(encoding="utf-8"))
            self.assert_embedded_cues(folder)


if __name__ == "__main__":
    unittest.main()

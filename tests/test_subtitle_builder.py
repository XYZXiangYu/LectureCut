"""Unit tests for subtitle_builder."""

import unittest

from lecturecut.subtitles.subtitle_builder import (
    WordTiming,
    cues_to_srt,
    cues_to_vtt,
    extract_words,
    format_srt_time,
    group_words_into_cues,
    parse_timestamp,
    transcript_text,
)


class SubtitleBuilderTests(unittest.TestCase):
    def test_copy_text_uses_paragraphs_and_optional_speakers(self):
        words = [dict(text=text, start=i, end=i+.5, speaker=speaker)
                 for i, (text, speaker) in enumerate([("Hello", "A"), (",", "A"),
                                                     ("world!", "A"), ("Hi.", "B")])]
        self.assertEqual(transcript_text(words), "Hello, world!\n\nHi.")
        self.assertEqual(transcript_text(words, True), "[A] Hello, world!\n\n[B] Hi.")

    def test_parse_timestamp_formats(self) -> None:
        self.assertAlmostEqual(parse_timestamp("1.25s"), 1.25)
        self.assertAlmostEqual(parse_timestamp("1250ms"), 1.25)
        self.assertAlmostEqual(parse_timestamp(2.5), 2.5)
        self.assertAlmostEqual(parse_timestamp("00:01:02,500"), 62.5)
        self.assertAlmostEqual(parse_timestamp({"seconds": 3, "nanos": 500_000_000}), 3.5)

    def test_extract_words_from_interaction_structure(self) -> None:
        fake_response = {
            "id": "interaction_123",
            "steps": [
                {
                    "content": [
                        {
                            "text": "Hello world. How are you?",
                            "annotations": [
                                {"type": "word_info", "text": "Hello", "start_offset": "0.10s", "end_offset": "0.45s", "speaker": "spk_0"},
                                {"type": "word_info", "text": "world.", "start_offset": "0.46s", "end_offset": "0.90s", "speaker": "spk_0"},
                                {"type": "word_info", "text": "How", "start_offset": "1.60s", "end_offset": "1.80s", "speaker": "spk_1"},
                                {"type": "word_info", "text": "are", "start_offset": "1.81s", "end_offset": "1.95s", "speaker": "spk_1"},
                                {"type": "word_info", "text": "you?", "start_offset": "1.96s", "end_offset": "2.30s", "speaker": "spk_1"},
                            ],
                        }
                    ]
                }
            ],
        }
        words = extract_words(fake_response)
        self.assertEqual([w.text for w in words], ["Hello", "world.", "How", "are", "you?"])
        self.assertAlmostEqual(words[0].start, 0.10)
        self.assertEqual(words[2].speaker, "spk_1")

    def test_group_words_breaks_on_sentence_and_pause(self) -> None:
        words = [
            WordTiming("Hello", 0.1, 0.4, "spk_0"),
            WordTiming("world.", 0.45, 0.9, "spk_0"),
            WordTiming("How", 1.6, 1.8, "spk_1"),
            WordTiming("are", 1.81, 1.95, "spk_1"),
            WordTiming("you?", 1.96, 2.3, "spk_1"),
        ]
        cues = group_words_into_cues(words, include_speakers=True)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0].text, "[spk_0] Hello world.")
        self.assertEqual(cues[1].text, "[spk_1] How are you?")

    def test_srt_and_vtt_output(self) -> None:
        words = [
            WordTiming("Testing", 0.0, 0.5),
            WordTiming("subtitles.", 0.5, 1.25),
        ]
        cues = group_words_into_cues(words)
        srt = cues_to_srt(cues)
        vtt = cues_to_vtt(cues)

        self.assertEqual(format_srt_time(3661.25), "01:01:01,250")
        self.assertIn("1\n00:00:00,000 --> 00:00:01,250\nTesting subtitles.", srt)
        self.assertTrue(vtt.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.250\nTesting subtitles."))

    def test_extract_words_from_chunked_bundle(self) -> None:
        chunked = {
            "chunks": [
                {
                    "index": 0,
                    "offset_seconds": 0.0,
                    "response": {"words": [{"word": "First", "start": 1.0, "end": 1.5}]},
                },
                {
                    "index": 1,
                    "offset_seconds": 900.0,
                    "response": {"words": [{"word": "Second", "start": 2.0, "end": 2.5}]},
                },
            ]
        }
        words = extract_words(chunked)
        self.assertEqual([w.text for w in words], ["First", "Second"])
        self.assertAlmostEqual(words[0].start, 1.0)
        self.assertAlmostEqual(words[1].start, 902.0)
        self.assertAlmostEqual(words[1].end, 902.5)


if __name__ == "__main__":
    unittest.main()

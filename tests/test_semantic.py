"""Semantic edits, API response validation and quota tests. No network calls."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from lecturecut.gemini import decisions
from lecturecut.editing import edit
from lecturecut.gemini.decision_limits import (
    DecisionBudget, MAX_ATTEMPTS, QuotaExhausted, TranscriptionBudget, WINDOW, api_request, retry_after,
)
from lecturecut.media import save_json, sha256
from lecturecut.editing.semantic import apply_scores, retained_words


def answer(keep=.05, filler=.6):
    p = dict.fromkeys(decisions.CRITERIA, 0.)
    p.update(keep=keep, cut_filler=filler, cut_chatter=1 - keep - filler)
    choice = max(p, key=p.get)
    return decisions.validated_answer(dict(probabilities=p, choice=choice, confidence=p[choice]))


class SemanticTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "timeline.json"
        self.cache = self.folder / "decisions.json"
        self.raw = self.folder / "raw.json"
        words = [dict(text=t, start=a, end=b) for t, a, b in [
            ("The", 0., .5), ("proof.", .5, 1.), ("Um.", 2., 2.4), ("Next.", 2.4, 3.),
        ]]
        save_json(self.raw, dict(words=words))
        self.data = dict(version=1, transcript_sha256=sha256(self.raw), words=words,
                         source=dict(path="source.mp4", fps="25", frames=100),
                         cuts=[dict(id="cut_0001", start_frame=30, end_frame=45,
                                    enabled=False, reason="silence")])
        save_json(self.path, self.data)
        self.lines = decisions.sentences(words)
        self.results = dict(key=decisions.fingerprint(self.data, self.lines), sentences=self.lines,
                            answers={"s0001": answer(.99, .005), "s0002": answer(),
                                     "s0003": answer(.8, .1)}, batches=[])
        save_json(self.cache, self.results)

    def test_scoring_once_and_offline_reuse(self):
        with patch("lecturecut.gemini.decisions.request_batch") as send:
            send.return_value = (self.results["answers"], {"total_input_tokens": 721})
            scores = decisions.score_transcript(self.raw, self.data, self.cache, refresh=True)
            self.assertEqual(len(scores["answers"]), 3)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(edit.main(["score", str(self.path), "--from-json", str(self.raw)]), 0)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(scores["answers"]["s0002"]["cut_probability"], .95)
            self.assertEqual(scores["answers"]["s0002"]["confidence"], .6)
            self.assertEqual(len(retained_words(edit.load_timeline(self.path))), 3)

    def test_resume_after_interrupted_batch(self):
        def fake(context, targets, estimate, budget):
            return {r["id"]: self.results["answers"][r["id"]] for r in targets}, {}

        one = fake([], self.lines[:1], 0, None)
        with patch("lecturecut.gemini.decisions.request_batch", side_effect=[one, RuntimeError("interrupted")]):
            with self.assertRaises(RuntimeError):
                decisions.score_transcript(self.raw, self.data, self.cache, 1, True)
        with patch("lecturecut.gemini.decisions.request_batch", side_effect=fake) as send:
            decisions.score_transcript(self.raw, self.data, self.cache)
            self.assertEqual([r["id"] for r in send.call_args.args[1]], ["s0002", "s0003"])

    def test_preview_off_restore_and_auto_without_network(self):
        def run(action, *extra):
            self.assertEqual(edit.main([action, str(self.path), *extra]), 0)
            d = edit.load_timeline(self.path)
            self.assertEqual(d["cuts"][0], self.data["cuts"][0])
            return [w["text"] for w in retained_words(d)]

        full = ["The", "proof.", "Um.", "Next."]
        short = ["The", "proof.", "Next."]
        with patch("lecturecut.gemini.decisions.request_batch", side_effect=AssertionError("network")):
            self.assertEqual(run("semantic", "--threshold", ".95", "--preview"), full)
            self.assertEqual(run("semantic", "--threshold", ".95"), short)
            self.assertEqual(run("semantic", "--threshold", ".96"), full)
            self.assertEqual(run("enable", "sem_s0002"), short)
            self.assertEqual(run("semantic", "--off"), full)
            self.assertEqual(run("semantic"), short)
            self.assertEqual(run("restore", "sem_s0002"), full)
            self.assertEqual(run("semantic", "--threshold", ".6"), full)
            self.assertEqual(run("auto", "sem_s0002"), short)
            self.assertEqual(run("render", "--subtitles-only"), short)
            self.assertNotIn("Um.", (self.folder / "semantic" / "edited.srt").read_text())

    def test_mismatch_and_malformed_score_fail_closed(self):
        before = self.path.read_bytes()
        self.raw.write_text("{}")
        with self.assertRaises(ValueError):
            decisions.score_transcript(self.raw, self.data, self.cache)
        self.results["answers"]["s0002"]["probabilities"]["keep"] = float("nan")
        self.cache.write_text(json.dumps(self.results))
        with self.assertRaises(ValueError):
            decisions.read_cache(self.cache, self.data, self.lines)
        self.assertEqual(self.path.read_bytes(), before)

    def test_vad_edges_and_review(self):
        apply_scores(self.data, self.results, .95, speech=[[0, 1], [1.9, 2.4], [2.4, 3]])
        filler = self.data["cuts"][2]
        self.assertEqual((filler["start_frame"], filler["end_frame"]), (45, 60))
        self.data["words"][2]["end"] = 2.05
        apply_scores(self.data, self.results, .95)
        self.assertFalse(self.data["cuts"][2]["enabled"])
        self.assertTrue(self.data["cuts"][2]["review"])


class RateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "usage.sqlite3"
        self.now = 1000.
        self.sleeps = []

        def advance(delay):
            self.assertGreater(delay, 0)
            self.sleeps.append(delay)
            self.now += delay

        for p in (patch("lecturecut.gemini.decision_limits.time.time", side_effect=lambda: self.now),
                  patch("lecturecut.gemini.decision_limits.time.sleep", side_effect=advance)):
            p.start()
            self.addCleanup(p.stop)

    def test_restart_and_actual_usage(self):
        first = DecisionBudget(1000, 10, self.db)
        first.account(first.reserve(600), 800)
        self.now += 20
        second = DecisionBudget(1000, 10, self.db)
        second.reserve(200)
        self.assertEqual(self.sleeps, [])
        second.reserve(1)
        self.assertEqual(self.sleeps, [WINDOW - 20])
        with self.assertRaises(ValueError):
            second.reserve(1001)

    def test_requests_per_minute_and_persistent_cooldown(self):
        limiter = DecisionBudget(10000, 1, self.db)
        limiter.reserve(1)
        ticket = limiter.reserve(1)
        limiter.account(ticket, 1, cooldown=90)
        DecisionBudget(10000, 1, self.db).reserve(5)
        self.assertEqual(self.sleeps, [WINDOW, 90])

    def test_recordings_share_the_same_key_budget_but_do_not_store_the_key(self):
        key = "test-key-not-a-real-credential"
        def budget(key):
            return TranscriptionBudget(1000, 3, self.db, rpd=2, api_key=key)

        budget(key).reserve(900)
        self.now += 10
        budget("other").reserve(900)
        self.assertFalse(self.sleeps)
        budget(key).reserve(101)
        self.assertEqual(self.sleeps, [WINDOW - 10])
        with self.assertRaises(QuotaExhausted):
            budget(key).before_upload()
        budget("other").reserve(100)
        self.assertNotIn(key.encode(), self.db.read_bytes())

    def test_busy_retries_charge_each_attempt_and_keep_cooldown_after_failure(self):
        busy = RuntimeError("Service unavailable")
        busy.code = 503
        budget = TranscriptionBudget(path=self.db, api_key="one", rpd=MAX_ATTEMPTS)
        send = Mock(side_effect=busy)
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            api_request(send, budget, estimate=100)
        self.assertEqual(send.call_count, MAX_ATTEMPTS)
        self.assertEqual(self.sleeps, [120] * (MAX_ATTEMPTS - 1))
        with self.assertRaises(QuotaExhausted):
            budget.reserve(1)
        TranscriptionBudget(path=self.db, api_key="two").reserve(1)
        self.assertEqual(len(self.sleeps), MAX_ATTEMPTS - 1)
        TranscriptionBudget(path=self.db, api_key="one").reserve(1)
        self.assertEqual(self.sleeps, [120] * MAX_ATTEMPTS)

    def test_daily_and_permanent_failures_never_spin(self):
        for code, message, kind in [(429, "RequestsPerDayPerProject", QuotaExhausted),
                                    (403, "invalid key 503", RuntimeError)]:
            error = RuntimeError(message)
            error.status_code = code
            send = Mock(side_effect=error)
            with self.assertRaises(kind):
                api_request(send, DecisionBudget(path=self.db), estimate=1)
            send.assert_called_once()
        self.assertFalse(self.sleeps)

    def test_daily_limit_resets_at_pacific_midnight(self):
        # 1970-01-01 07:59 UTC is still December 31 in California.
        self.now = 8 * 3600 - 60
        DecisionBudget(path=self.db, rpd=1).reserve(5)
        with self.assertRaisesRegex(RuntimeError, "daily"):
            DecisionBudget(path=self.db, rpd=1).reserve(5)
        self.now += 60
        DecisionBudget(path=self.db, rpd=1).reserve(5)
        self.assertEqual(self.sleeps, [])

    def test_packing_splits_oversized_batches(self):
        lines = [dict(id=str(n), text="x" * 100) for n in range(50)]
        batches = list(decisions.batches(lines, {}, 1000, 3000))
        self.assertGreater(len(batches), 1)
        self.assertTrue(all(cost <= 3000 for context, rows, cost in batches))
        self.assertEqual([s for context, rows, cost in batches for s in rows], lines)
        with self.assertRaises(ValueError):
            list(decisions.batches(lines, {}, 100, 10))

    def test_server_retry_delay_and_reservation_per_attempt(self):
        error = RuntimeError("limited")
        error.status_code = 429
        error.response = SimpleNamespace(headers={"Retry-After": "89"})
        error.body = {"error": {"details": [{"retryDelay": "193s"}]}}
        self.assertEqual(retry_after(error), 193)
        response = SimpleNamespace(answers={"s1": Mock(model_dump=lambda: answer())}, usage=None)
        limiter = DecisionBudget(10000, 20, self.db)
        line = {"id": "s1", "text": "Hello."}
        with patch("google.genai.Client") as sdk, patch.dict("os.environ", GEMINI_API_KEY="test"):
            client = sdk.return_value.__enter__.return_value
            client.decisions.create.side_effect = [error, response]
            with patch.object(limiter, "reserve", wraps=limiter.reserve) as reserve:
                decisions.request_batch([line], [line], 1000, limiter)
                self.assertEqual(reserve.call_count, 2)
            self.assertEqual(self.sleeps, [193])
            self.assertEqual(client.decisions.create.call_args.kwargs["model"], "gemini-decision-2")


if __name__ == "__main__":
    unittest.main()

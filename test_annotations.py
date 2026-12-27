"""Synthetic fixtures only. No user keys, uploads, media files or live clipboard."""

import importlib.util
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from annotations import Notebook
from explanations import ExplanationTrack, Explanations, Passage, visual_id
from gemini_keys import ENV_NAMES, KeyStore, media_environment, provider_keys, safe_error
from media import save_json, sha256
from note_api import MODELS, URLS, NoteAPI, input_reserve, make_request, response_text
from note_sources import pack, prepare
from note_tasks import Task
from slides import Alignment, Deck, Page, SlideTrack, Visit, page_elements

TOKEN = "artificial-key-not-a-credential"
ELEMENTS = (("T1", (1, 2, 20, 50), "Refraction"),)


def note(packet, first=1, last=None, **edits):
    row = dict(slide=packet.name, first=first, last=last or len(packet.indices),
               kind="explanation", title="Light", body="A ray changes direction.", anchor="PAGE")
    row.update(edits)
    return row


def draft(task):
    return json.dumps(dict(task=task.id, notes=[note(p) for p in task.packets]))


def audit(task, *changes):
    return json.dumps(dict(task=task.id, checked=task.names, changes=changes))


def response(provider, text):
    blocks = [dict(type="text", text=text)]
    if provider == "gemini":
        return dict(status="completed", steps=[dict(type="thought", content=[]),
                                              dict(type="model_output", content=blocks)],
                    usage=dict(total_input_tokens=125, total_output_tokens=48))
    if provider == "openai":
        return dict(status="completed", output=[dict(type="message", content=[dict(type="output_text", text=text)])],
                    usage=dict(input_tokens=125, output_tokens=48))
    return dict(stop_reason="end_turn", content=blocks, usage=dict(input_tokens=125, output_tokens=48))


def reply(data, status=200):
    return Mock(status_code=status, headers={}, json=lambda: data)


class LectureFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "project.json"
        self.words = [dict(text=t, speaker="Private A" if i < 6 else "Private B", start=i, end=i+.9)
                      for i, t in enumerate("Light bends. Here is why. Indeed. What if red? Return to refraction. Aside.".split())]
        self.source = dict(sha256="test-source", fps="1", frames=20)
        save_json(self.project, dict(source=self.source, words=self.words))
        decks = []
        for name in ("first.pdf", "second.pdf"):
            path = self.root / name
            path.write_bytes(name.encode())
            decks.append(Deck(name, sha256(path), 8, 2, 4))
        self.A, self.B = (Page(d.id, 2) for d in decks)
        self.slides = SlideTrack(self.project, self.source)
        self.slides.change(Alignment(tuple(decks), (Visit(0, 6, self.A), Visit(6, 9, self.B),
                                     Visit(9, 12, self.A), Visit(12, 20, None)), scanned=True))
        self.track = ExplanationTrack(self.slides, self.words)
        self.track.accept(Explanations((Passage(0, 2, self.A), Passage(2, 6, self.A, (self.B,)),
                                       Passage(6, 9, self.B), Passage(9, 12, self.A, review=True),
                                       Passage(12, 13, None)), visual_id(self.slides.alignment), self.track.timing))
        self.patcher = patch("note_sources.page_elements", return_value=("Optics", ELEMENTS))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.book = Notebook(self.track)
        self.task = next(self.book.tasks())


class NoteTests(LectureFixture):
    def test_multi_deck_returns_general_and_no_personal_metadata(self):
        self.assertEqual(self.task.names, ["D1P2", "D2P2", "GENERAL"])
        self.assertEqual(self.task.packets[0].indices, (0, 1, 3))
        text = self.task.prompt()
        for value in (str(self.root), "first.pdf", "Private A", "Private B", self.A.deck):
            self.assertNotIn(value, text)
        for value in ("[S1]", "[S2]", "Later return", "3* |", "T1 Refraction"):
            self.assertIn(value, text)
        self.assertEqual(self.book.coverage()["words"], 13)
        self.assertEqual(self.book.coverage()["missing"], 5)
        self.assertFalse(self.book.path.exists())

    def test_clipboard_import_reopen_audit_and_source_indices(self):
        sources = (self.project, self.slides.path, self.track.path)
        before = [f.read_bytes() for f in sources]
        text = "Here you go.\n" + chr(96)*3 + "json\n" + draft(self.task) + "\n" + chr(96)*3
        self.book.accept(self.task, text)
        reopened = Notebook(self.track)
        self.assertEqual(reopened.remaining(), (0, 1))
        review = next(reopened.tasks())
        self.assertNotEqual(review.id, self.task.id)
        self.assertIn("DRAFT NOTES", review.prompt())
        first = review.packets[0]
        corrected = note(first, body="A ray changes direction at a boundary.", reason="Add context", anchor="T1")
        reopened.accept(review, audit(review, corrected))
        final = Notebook(self.track)
        self.assertEqual(final.remaining(), (0, 0))
        self.assertEqual(final.rows(first)[0]["body"], corrected["body"])
        self.assertNotIn("boundary", final.rows(first, draft=True)[0]["body"])
        self.assertEqual(final.coverage()["corrections"], 1)
        self.assertEqual(final.coverage()["cited_words"], 13)
        self.assertEqual(final.coverage()["review"], 1)
        self.assertEqual(final.coverage()["audited"], 3)
        self.assertEqual(before, [f.read_bytes() for f in sources])
        text = final.page_text(first, include_original=True)
        self.assertIn("Return to refraction.", text)
        self.assertNotIn("What if red?", text)
        self.assertEqual(final.entry(first)["ranges"], [[0, 2], [2, 6], [9, 12]])

    def test_gaps_preserved_and_repair_requires_exact_existing_range(self):
        data = json.loads(draft(self.task))
        data["notes"][0]["last"] = 1
        self.book.accept(self.task, json.dumps(data))
        self.assertEqual(self.book.coverage()["missing"], 2)
        self.assertEqual(self.book.coverage()["cited_words"], 6)
        first = self.task.packets[0]
        self.assertIn("Here is why.", self.book.page_text(first))
        review = next(self.book.tasks())
        before = self.book.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "missing range"):
            self.book.accept(review, audit(review))
        self.assertIn("D1P2 1-1, 2-3", review.fix_request("Incorrect range"))
        with self.assertRaisesRegex(ValueError, "must match"):
            self.book.accept(review, audit(review, note(first, 1, 2, reason="test")))
        with self.assertRaisesRegex(ValueError, "check every"):
            review.parse(json.dumps(dict(task=review.id, checked=[], changes=[])))
        self.assertEqual(self.book.path.read_bytes(), before)
        self.book.accept(review, audit(review, note(first, 2, 3, reason="Complete gaps")))
        self.assertEqual(self.book.coverage()["missing"], 0)

    def test_invalid_replies_never_saved(self):
        data = json.loads(draft(self.task))
        for mutate in [dict(first=True), dict(last=99), dict(first=0), dict(last=-1),
                       dict(anchor="Q0"), dict(kind="other"), dict(slide="D2P9"), dict(body="")]:
            with self.subTest(fields=mutate), self.assertRaises(ValueError):
                self.book.accept(self.task, json.dumps(dict(data, notes=[dict(data["notes"][0], **mutate),
                                                                       *data["notes"][1:]])))
        for text in ("not json", "[]", '{"a":1,"a":2}', draft(self.task)[:-1],
                     json.dumps(dict(data, task="different")), json.dumps(dict(data, notes=[])),
                     json.dumps(dict(data, notes=data["notes"] * 2))):
            with self.assertRaises(ValueError):
                self.book.accept(self.task, text)
        self.assertFalse(self.book.path.exists())

    def test_large_batches_keep_source_ids_and_split_at_budget(self):
        with patch("note_sources.MAX_PAGES", 1):
            book = Notebook(self.track)
        self.assertEqual(len(book.groups), 3)
        large = book.plan(large=True)
        self.assertEqual(book.remaining(large), (1, 1))
        draft_job = next(book.tasks(groups=large))
        book.accept(draft_job, draft(draft_job))
        review = next(book.tasks(groups=book.plan(large=True)))
        self.assertTrue(review.audit)
        self.assertEqual(review.names, draft_job.names)
        with patch("note_api.GEMINI_INPUT_LIMIT", 11000):
            self.assertGreater(len(book.plan(large=True)), 1)
        book.accept(review, audit(review))
        self.assertEqual(book.remaining(), (0, 0))

    def test_small_prompts_recombine_without_duplicate_work(self):
        first = next(self.book.tasks(single=True))
        self.assertEqual(len(first.packets), 1)
        self.book.accept(first, draft(first))
        reopened = Notebook(self.track)
        self.assertEqual(reopened.remaining(), (1, 1))
        rest = next(reopened.tasks())
        self.assertEqual(rest.names, ["D2P2", "GENERAL"])
        with self.assertRaisesRegex(ValueError, "updated"):
            reopened.accept(self.task, draft(self.task))
        reopened.accept(rest, draft(rest))
        one = next(reopened.tasks(single=True))
        self.assertTrue(one.audit)
        reopened.accept(one, audit(one))
        review = next(reopened.tasks())
        self.assertEqual(review.names, rest.names)
        reopened.accept(review, audit(review))
        self.assertEqual(reopened.remaining(), (0, 0))
        self.assertEqual(reopened.coverage()["cited_words"], 13)

    def test_changed_page_during_generation_cannot_receive_stale_prose(self):
        self.track.change(self.track.alignment.assign(0, self.B))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.book.accept(self.task, draft(self.task))
        self.assertFalse(self.book.path.exists())

    def test_external_edits_and_stale_answers(self):
        other = Notebook(self.track)
        self.book.accept(self.task, draft(self.task))
        with self.assertRaisesRegex(ValueError, "another window"):
            other.accept(self.task, draft(self.task))
        with self.assertRaisesRegex(ValueError, "updated"):
            self.book.accept(self.task, draft(self.task))
        review = next(self.book.tasks())
        before = self.book.path.read_bytes()
        self.track.change(self.track.alignment.assign(0, self.B))
        with self.assertRaises(ValueError):
            review.parse(draft(self.task))
        fresh = Notebook(self.track)
        self.assertEqual(next(fresh.tasks()).names, ["D1P2", "D2P2"])
        self.assertTrue(fresh.entry(fresh.packets[2]))
        self.assertEqual(self.book.path.read_bytes(), before)

    def test_protect_changed_transcript_pdf_and_slide_visits(self):
        data = self.project.read_bytes()
        save_json(self.project, dict(source=self.source, words=self.words[1:]))
        with self.assertRaisesRegex(ValueError, "timed transcript"):
            self.book.check(self.task)
        self.project.write_bytes(data)
        pdf = self.root / "first.pdf"
        pdf.write_bytes(b"moved")
        with self.assertRaisesRegex(ValueError, "missing or changed"):
            self.book.check(self.task)
        pdf.write_bytes(b"first.pdf")
        self.slides.change(self.slides.alignment.assign(0, self.B))
        with self.assertRaisesRegex(ValueError, "changed"):
            prepare(self.track)
        self.assertFalse(self.book.path.exists())

    def test_long_slide_is_split_and_untouched_pages_stay_identifiable(self):
        with patch("note_sources.MAX_PASSAGES", 2):
            packets = prepare(self.track)
            groups = pack(packets)
        self.assertEqual(packets[0].name, "D1P2_1")
        self.assertEqual(packets[1].name, "D1P2_2")
        self.assertEqual(sorted(i for g in groups for p in g for i in p.indices), list(range(5)))
        self.assertTrue(all(sum(len(p.indices) for p in g) <= 2 for g in groups))
        self.assertNotEqual(Task(groups[0]).id, Task(groups[1]).id)
        self.assertEqual(packets[-1].key, self.task.packets[-1].key)


class ProviderTests(LectureFixture):
    def test_request_formats_and_response_decoding(self):
        for provider, models in MODELS.items():
            body = make_request(provider, models[0], self.task, [("D1P2", "photo")])
            self.assertIn("photo", json.dumps(body))
            self.assertNotIn(TOKEN, json.dumps(body))
            self.assertNotIn(str(self.root), json.dumps(body))
            self.assertNotIn("tools", body)
            if provider == "gemini":
                self.assertFalse(body["store"])
                self.assertEqual(body["response_format"]["mime_type"], "application/json")
            elif provider == "claude":
                self.assertEqual(body["output_config"]["format"]["type"], "json_schema")
            else:
                self.assertFalse(body["store"])
                self.assertTrue(body["text"]["format"]["strict"])
            self.assertEqual(response_text(provider, response(provider, "full")), "full")
            with self.assertRaises(ValueError):
                response_text(provider, dict(status="incomplete", stop_reason="max_tokens"))

    @patch("note_api.requests.Session.post")
    def test_provider_isolation_no_implicit_retry_or_billing_fallback(self, post):
        for provider in MODELS:
            api = NoteAPI(provider, TOKEN, usage_dir=self.root, images=False)
            post.return_value = reply(response(provider, draft(self.task)))
            text, receipt = api.call(self.task, {})
            self.task.parse(text)
            self.assertEqual(receipt["provider"], provider)
            self.assertEqual(receipt["input_tokens"], 125)
            self.assertEqual(post.call_args.args[0], URLS[provider])
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            self.assertNotIn(TOKEN, json.dumps(post.call_args.kwargs["json"]))
            self.assertIn(TOKEN, str(post.call_args.kwargs["headers"]))
            self.assertEqual(api.calls, 1)
        self.assertEqual(post.call_count, 3)
        with self.assertRaises(ValueError):
            NoteAPI("gemini", TOKEN, model="other")
        with self.assertRaises(ValueError):
            NoteAPI("openai", TOKEN, model="http://example.com")
        with self.assertRaises(ValueError):
            NoteAPI("claude", None)

    @patch("note_api.requests.Session.post")
    def test_quota_failed_calls_reserved_once_errors_do_not_echo_keys(self, post):
        api = NoteAPI("gemini", TOKEN, usage_dir=self.root, images=False)
        post.return_value = reply({"error": {"message": TOKEN}}, 429)
        with self.assertRaisesRegex(RuntimeError, "429") as error:
            self.book.run(api)
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertEqual(post.call_count, 1)
        self.assertFalse(self.book.path.exists())
        budget = api.budgets[api.models[0]]
        self.assertEqual((budget.rpm, budget.tpm, budget.rpd), (4, 190000, 20))
        with closing(sqlite3.connect(budget.path)) as db, db:
            self.assertEqual(db.execute("SELECT attempts FROM daily").fetchone()[0], 1)
            self.assertGreater(db.execute("SELECT blocked_until FROM requests").fetchone()[0], time.time())
            db.execute("UPDATE daily SET attempts=20")
        again = NoteAPI("gemini", TOKEN, usage_dir=self.root, images=False)
        with self.assertRaisesRegex(RuntimeError, "daily"):
            self.book.run(again)
        self.assertEqual(post.call_count, 1)
        self.assertGreater(input_reserve(self.task, True), input_reserve(self.task, False))

    @patch("note_api.requests.Session.post")
    def test_transient_failure_redaction_and_recovery(self, post):
        api = NoteAPI("openai", TOKEN, images=False, model="my-model")
        post.side_effect = requests.Timeout(TOKEN)
        with self.assertRaises(RuntimeError) as error:
            self.book.run(api)
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertFalse(self.book.path.exists())
        post.side_effect = None
        post.return_value = reply(response("openai", TOKEN))
        with self.assertRaisesRegex(RuntimeError, "credential"):
            self.book.run(api)
        self.assertFalse(list(self.root.glob("notes-reply*")))
        post.return_value = reply(response("openai", "incomplete"))
        with self.assertRaisesRegex(ValueError, "paste a corrected reply"):
            self.book.run(api)
        self.assertEqual(next(self.root.glob("notes-reply*")).read_text(), "incomplete")
        self.assertFalse(self.book.path.exists())

    @patch("note_api.requests.Session.post")
    def test_runner_resume_cancel_limit_and_no_changes_after_full_run(self, post):
        api = NoteAPI("gemini", TOKEN, usage_dir=self.root, images=False)
        post.return_value = reply(response("gemini", draft(self.task)))
        with self.assertRaises(InterruptedError):
            self.book.run(api, cancelled=lambda: True)
        self.assertFalse(post.called)
        self.book.run(api, 1)
        self.assertEqual(self.book.remaining(), (0, 1))
        saved = self.book.path.read_bytes()
        self.assertNotIn(TOKEN.encode(), saved)
        self.assertEqual(post.call_count, 1)
        book = Notebook(self.track)
        book.run(api, drafts_only=True)
        self.assertEqual(book.path.read_bytes(), saved)
        review = next(book.tasks())
        post.return_value = reply(response("gemini", audit(review)))
        book.run(api)
        final = book.path.read_bytes()
        self.assertNotEqual(saved, final)
        self.assertEqual([x["model"] for x in book.data["requests"]], list(MODELS["gemini"]))
        book.run(api)
        self.assertEqual(book.path.read_bytes(), final)
        self.assertEqual(post.call_count, 2)

    @patch("note_api.requests.Session.post")
    def test_separate_draft_and_review_models(self, post):
        api = NoteAPI("openai", TOKEN, model="gpt-6-luna", review_model="gpt-6.1-terra", images=False)
        post.return_value = reply(response("openai", draft(self.task)))
        self.book.run(api, drafts_only=True)
        self.assertEqual(post.call_args.kwargs["json"]["model"], "gpt-6-luna")
        self.assertEqual(post.call_args.kwargs["json"]["reasoning"], {"effort": "low"})
        task = next(self.book.tasks())
        post.return_value = reply(response("openai", audit(task)))
        self.book.run(api)
        self.assertEqual(post.call_args.kwargs["json"]["model"], "gpt-6.1-terra")
        self.assertEqual([r["model"] for r in self.book.data["requests"]], list(api.models))
        self.assertEqual(post.call_count, 2)
        claude = NoteAPI("claude", TOKEN, model="claude-haiku-5-5", review_model="claude-sonnet-5-6")
        self.assertEqual(claude.models, ("claude-haiku-5-5", "claude-sonnet-5-6"))
        self.assertEqual(claude._headers()['Authorization'], "Bearer " + TOKEN)

    def test_reject_misdirected_keys_or_keys_in_model_field(self):
        for provider, prefix in [("gemini", "sk-ant-"), ("claude", "sk-proj-"), ("openai", "AIza")]:
            with self.assertRaisesRegex(ValueError, "corresponding"):
                NoteAPI(provider, prefix+TOKEN)
            with self.assertRaisesRegex(ValueError, "corresponding"):
                KeyStore(provider=provider).set(prefix+TOKEN)
        for kwargs in ({"review_model": TOKEN}, {"model": "sk-ant-"+TOKEN},
                       {"review_model": "different/provider"}):
            with self.assertRaises(ValueError):
                NoteAPI("openai", TOKEN, **kwargs)
        with self.assertRaises(ValueError):
            NoteAPI("gemini", TOKEN, review_model="other")

    def test_store_namespace_and_environment_redaction(self):
        self.assertEqual(len({s.target for s in provider_keys.values()}), 3)
        variables = {var: name + TOKEN for name, var in ENV_NAMES.items()}
        with patch.dict(os.environ, variables):
            for name, var in ENV_NAMES.items():
                store = KeyStore(provider=name)
                self.assertEqual(store.current(), (variables[var], "Environment"))
                self.assertNotIn(var, media_environment())
                self.assertNotIn(TOKEN, safe_error(ValueError(variables[var])))
        self.assertNotIn(TOKEN, safe_error(RuntimeError("Authorization: Bearer " + TOKEN)))
        self.assertNotIn(TOKEN, safe_error(RuntimeError("x-api-key=" + TOKEN)))


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "Desktop player required")
class NoteDialogTests(LectureFixture):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_explicit_copypaste_and_invalid_retry_without_network_or_credentials(self):
        from note_dialog import NoteDialog
        clipboard = Mock()
        with patch("note_dialog.QApplication.clipboard", return_value=clipboard), \
                patch.object(KeyStore, "current", side_effect=AssertionError("credential read")), \
                patch("requests.Session.post", side_effect=AssertionError("network")):
            d = NoteDialog(None, self.track, self.A)
            self.addCleanup(d.close)
            d.show()
            self.app.processEvents()
            self.assertEqual(d.tabs.currentIndex(), 0)
            self.assertFalse(d.start.isEnabled())
            self.assertFalse(clipboard.text.called)
            d.copy_btn.click()
            self.assertEqual(clipboard.setText.call_args.args[0], self.task.prompt())
            clipboard.text.return_value = "{}"
            d.paste_btn.click()
            self.assertFalse(d.save_btn.isEnabled())
            self.assertTrue(d.fix.isVisible())
            d.fix.click()
            self.assertIn(self.task.id, clipboard.setText.call_args.args[0])
            self.assertFalse(self.book.path.exists())
            clipboard.text.return_value = draft(self.task)
            d.paste_btn.click()
            self.assertTrue(d.save_btn.isEnabled())
            self.assertIs(d.responses.currentWidget(), d.preview)
            self.assertIn("A ray changes direction", d.preview.toPlainText())
            d.raw.click()
            self.assertIs(d.responses.currentWidget(), d.reply)
            clipboard.text.return_value = " "
            d.paste_btn.click()
            self.assertEqual(d.reply.toPlainText(), draft(self.task))
            self.assertFalse(d.single.isEnabled())
            d.save_btn.click()
            self.assertTrue(d.task.audit)
            self.assertEqual(d.reply.toPlainText(), "")
            d.reply.setPlainText(audit(d.task))
            d.save_btn.click()
            self.assertEqual(d.tabs.currentIndex(), 2)
            self.assertIsNone(d.task)
            self.assertIn("A ray changes direction", d.output.toPlainText())
            d.original.click()
            d.copy_notes()
            self.assertIn("Return to refraction.", clipboard.setText.call_args.args[0])
            self.assertEqual(Notebook(self.track).coverage()["missing"], 0)

    def test_one_page_controls_and_link_to_original_passage(self):
        from note_dialog import NoteDialog
        from PySide6.QtGui import QPixmap
        with patch("slide_panel.PageView.render", lambda view, *args: view.display(QPixmap(410, 250))):
            d = NoteDialog(None, self.track, self.A)
            self.addCleanup(d.close)
            d.show()
            d.single.click()
            self.assertEqual(d.task.names, ["D1P2"])
            d.reply.setPlainText("invalid")
            d.clear.click()
            self.assertTrue(d.single.isEnabled())
            p = d.task.packets[0]
            text = json.dumps(dict(task=d.task.id, notes=[note(p, 1, 2), note(p, 3, 3, anchor="T1")]))
            d.reply.setPlainText(text)
            d.save_btn.click()
            d.tabs.setCurrentIndex(2)
            d.topic.setCurrentIndex(1)
            self.assertIn("Refraction", d.anchor_label.text())
            d.original.click()
            self.assertEqual(d.topic.currentIndex(), 1)
            self.assertIn("Return to refraction", d.output.toPlainText())
            d.locate()
            self.assertEqual(d.passage_index, 3)

    def test_opt_in_and_explicit_provider_job(self):
        from note_dialog import NoteDialog
        with patch.object(KeyStore, "current", return_value=(TOKEN, "This session")) as store, \
                patch("note_api.requests.Session.post", return_value=reply(response("openai", draft(self.task)))) as post:
            d = NoteDialog(None, self.track)
            self.addCleanup(d.close)
            d.show()
            d.tabs.setCurrentIndex(1)
            d.provider.setCurrentIndex(1)
            d.consent.click()
            d.provider.setCurrentIndex(2)
            self.assertFalse(d.consent.isChecked())
            d.consent.click()
            d.model.setCurrentText("gpt-6-luna")
            self.assertFalse(d.consent.isChecked())
            d.consent.click()
            d.review_model.setCurrentText("gpt-6.1-terra")
            self.assertFalse(d.consent.isChecked())
            d.images.setChecked(False)
            d.limit.setValue(1)
            store.assert_not_called()
            self.assertFalse(d.start.isEnabled())
            d.consent.click()
            d.start.click()
            until = time.monotonic()+8
            while d.job and time.monotonic() < until:
                self.app.processEvents()
                time.sleep(.01)
            self.assertIsNone(d.job)
            self.assertEqual(d.book.remaining(), (0, 1))
            self.assertEqual(post.call_args.args[0], URLS["openai"])
            self.assertEqual(post.call_args.kwargs["json"]["model"], "gpt-6-luna")
            self.assertEqual(d.review_model.currentText(), "gpt-6.1-terra")
            self.assertEqual(d.model.currentText(), "gpt-6-luna")
            self.assertEqual(post.call_count, 1)
            self.assertFalse(d.consent.isChecked())
            self.assertNotIn(TOKEN, d.status.text())

    @unittest.skipUnless(importlib.util.find_spec("pypdfium2"), "PDFium required")
    def test_pdf_element_bounds_use_top_left_origin(self):
        from PySide6.QtGui import QPainter, QPdfWriter, QFont
        path = self.root / "sample.pdf"
        writer = QPdfWriter(str(path))
        writer.setResolution(100)
        painter = QPainter(writer)
        painter.setFont(QFont("Arial", 16))
        painter.drawText(70, 70, "Optical waves")
        painter.drawText(100, 430, "Reflection")
        painter.end()
        del painter, writer
        text, elems = page_elements(path, sha256(path), 1)
        self.assertIn("Optical waves", text)
        self.assertEqual(len(elems), 2)
        self.assertTrue(all(0 <= n <= 1000 for _, box, _ in elems for n in box))
        self.assertLess(elems[0][1][1], elems[1][1][1])
        self.assertEqual(elems[0][0], "T1")


if __name__ == "__main__":
    unittest.main()

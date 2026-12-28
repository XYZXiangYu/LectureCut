"""Credential tests use artificial keys and never touch the user's credential store."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from lecturecut.gemini import gemini_keys
from lecturecut.gemini.gemini_keys import KeyStore, media_environment, safe_error


FAKE = "fake-key-for-local-tests-123"


class IsolatedKeys(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / ".env"
        for mock in (patch.object(gemini_keys, "ENV_FILE", self.path),
                     patch.dict(os.environ, GEMINI_API_KEY="")):
            mock.start()
            self.addCleanup(mock.stop)


class KeyTests(IsolatedKeys):
    def test_create_replace_and_remove_preserves_other_settings(self):
        for encoding in ("utf-8", "utf-8-sig"):
            original = "# Local settings\nOTHER='keep me'\n"
            self.path.write_text(original, encoding=encoding)
            store = KeyStore()
            store.set(" " + FAKE + " ", remember=True)
            self.assertEqual(KeyStore().current(), (FAKE, "Lecture Cut .env"))
            self.assertEqual(gemini_keys.configured_key(), store.current())
            store.set("new-" + FAKE, remember=True, expected=FAKE)
            self.assertEqual(KeyStore().current()[0], "new-" + FAKE)
            with self.assertRaises(RuntimeError):
                store.forget_saved(FAKE)
            store.forget_saved("new-" + FAKE)
            self.assertEqual(self.path.read_text(encoding=encoding), original)
            self.assertIsNone(store.current()[0])

    def test_environment_fallback_and_session_override(self):
        os.environ["GEMINI_API_KEY"] = "existing"
        store = KeyStore()
        self.assertEqual(store.current(), ("existing", "Environment"))
        store.set(FAKE)
        self.assertFalse(self.path.exists())
        self.assertNotIn(FAKE, repr(store))
        self.assertEqual(store.current(), (FAKE, "This session"))
        store.set(FAKE, remember=True)
        self.assertEqual(store.current(), (FAKE, "Lecture Cut .env"))
        self.assertEqual(gemini_keys.configured_key(), ("existing", "Environment"))
        store.forget_saved(FAKE)
        self.assertEqual(store.current(), ("existing", "Environment"))
        self.assertNotIn("GEMINI_API_KEY", media_environment())

    def test_write_failure_is_private_and_preserves_session(self):
        store = KeyStore()
        store.set("session-"+FAKE)
        with patch("lecturecut.gemini.gemini_keys.set_key", side_effect=PermissionError(FAKE)):
            with self.assertRaises(RuntimeError) as error:
                store.set(FAKE, remember=True)
        self.assertNotIn(FAKE, str(error.exception))
        self.assertEqual(store.current()[1], "This session")
        self.assertFalse(self.path.exists())

    def test_safe_errors_and_child_environment(self):
        with patch.dict(os.environ, GOOGLE_API_KEY="another-key-value"):
            error = RuntimeError(f"failure {FAKE} another-key-value ?key=extra-token&test=true")
            message = safe_error(error, FAKE)
            for value in (FAKE, "another-key-value", "extra-token"):
                self.assertNotIn(value, message)
            self.assertNotIn("GOOGLE_API_KEY", media_environment())
        with self.assertRaises(ValueError):
            KeyStore().set("missing... key")

    def test_decisions_uses_explicit_key(self):
        from lecturecut.gemini.decisions import request_batch
        from tests.test_semantic import answer
        budget = Mock()
        item = {"id": "s1", "text": "Test."}
        with patch("google.genai.Client") as sdk:
            reply = sdk.return_value.__enter__.return_value.decisions.create.return_value
            reply.answers = {"s1": Mock(model_dump=lambda: answer())}
            reply.usage = None
            request_batch([item], [item], 500, budget, api_key=FAKE)
            self.assertEqual(sdk.call_args.kwargs["api_key"], FAKE)
            self.assertEqual(sdk.call_args.kwargs["http_options"]["base_url"], gemini_keys.ENDPOINT)


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "Optional desktop player")
class KeyDialogTests(IsolatedKeys):
    def test_save_with_enter_replace_and_remove(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from lecturecut.ui.key_dialog import KeyDialog
        app = QApplication.instance() or QApplication([])
        d = KeyDialog(store=KeyStore())
        d.show()
        app.processEvents()
        self.assertTrue(d.field.hasFocus())
        self.assertEqual(d.field.echoMode(), QLineEdit.Password)
        d.field.setText(FAKE)
        self.assertNotIn(FAKE, d.field.displayText())
        QTest.keyClick(d.field, Qt.Key_Return)
        self.assertEqual(d.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(d.field.text(), "")
        self.assertEqual(KeyStore().current()[0], FAKE)
        d = KeyDialog(store=KeyStore())
        self.assertNotIn(FAKE, d.source.text())
        self.assertEqual(d.apply_btn.text(), "Replace saved key")
        d.field.setText("new-" + FAKE)
        d.apply_btn.click()
        self.assertEqual(KeyStore().current()[0], "new-" + FAKE)
        d = KeyDialog(store=KeyStore())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            d.remove.click()
        self.assertEqual(KeyStore().current()[0], "new-" + FAKE)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            d.remove.click()
        self.assertIsNone(KeyStore().current()[0])
        d.close()

    def test_session_only(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from lecturecut.ui.key_dialog import KeyDialog
        app = QApplication.instance() or QApplication([])
        store = KeyStore()
        d = KeyDialog(store=store)
        d.field.setText(FAKE)
        d.session_btn.click()
        self.assertFalse(self.path.exists())
        self.assertEqual(store.current()[0], FAKE)
        d = KeyDialog(store=store)
        d.remove.click()
        self.assertIsNone(store.current()[0])
        d.close()

    def test_default_offline_and_worker_error_redaction(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from lecturecut.ui.new_video import NewVideoDialog, PipelineJob
        app = QApplication.instance() or QApplication([])
        with patch.object(gemini_keys.desktop_keys, "current", side_effect=AssertionError("vault")):
            d = NewVideoDialog()
            self.assertIn("Offline", d.notice.text())
            self.assertTrue(d.confirm_cloud.isHidden())
        with patch.object(gemini_keys.desktop_keys, "current", return_value=(FAKE, "Environment")):
            d.transcript.setCurrentIndex(0)
            self.assertIn("extracted audio", d.notice.text())
            self.assertNotIn(FAKE, d.notice.text())
            d.confirm_cloud.setChecked(True)
            d.semantic.setCurrentIndex(0)
            self.assertFalse(d.confirm_cloud.isChecked())
            self.assertIn("transcript text", d.notice.text())
            d.confirm_cloud.setChecked(True)
            d.video.setText("different.mp4")
            self.assertFalse(d.confirm_cloud.isChecked())
            d.close()
            app.processEvents()
        with patch("lecturecut.ui.new_video.process_video", side_effect=RuntimeError(FAKE)):
            job = PipelineJob(None, api_key=FAKE)
            job.run()
            self.assertNotIn(FAKE, job.error)
            self.assertIsNone(job._api_key)

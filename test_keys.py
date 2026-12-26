"""Credential tests use artificial keys and never touch the user's credential store."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import gemini_keys
from gemini_keys import KeyStore, media_environment, safe_error


FAKE = "fake-key-for-local-tests-123"


class KeyTests(unittest.TestCase):
    def test_file_fallback_is_read_only_and_does_not_change_environment(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GEMINI_API_KEY=""), \
                patch.object(gemini_keys, "win32cred", None), \
                patch.object(gemini_keys, "ENV_FILE", Path(tmp) / ".env") as dotenv:
            original = "GEMINI_API_KEY=" + FAKE
            dotenv.write_text(original, encoding="utf-8")
            store = KeyStore()
            self.assertEqual(store.current(), (FAKE, "Project .env"))
            self.assertEqual(gemini_keys.configured_key(), store.current())
            store.set("temporary-" + FAKE)
            store.clear_session()
            self.assertEqual(dotenv.read_text(encoding="utf-8"), original)
            self.assertEqual(os.environ["GEMINI_API_KEY"], "")

    def test_environment_works_without_loading_saved_secrets(self):
        store = KeyStore()
        with patch.dict(os.environ, GEMINI_API_KEY=FAKE), \
                patch.object(store, "_read_windows", side_effect=AssertionError("vault")), \
                patch.object(gemini_keys, "dotenv_values", side_effect=AssertionError("dotenv")):
            self.assertEqual(gemini_keys.configured_key(), (FAKE, "Environment"))
            self.assertEqual(store.current(), (FAKE, "Environment"))
            store.set("temporary-" + FAKE)
            self.assertEqual(store.current()[1], "This session")
            store.clear_session()
            self.assertEqual(store.current(), (FAKE, "Environment"))
            self.assertEqual(os.environ["GEMINI_API_KEY"], FAKE)

    def test_session_overrides_config_and_forget_restores_fallback(self):
        store = KeyStore()
        with patch.object(gemini_keys, "win32cred", None), patch.dict(os.environ, GEMINI_API_KEY="existing"):
            store.set(FAKE)
            self.assertEqual(store.current(), (FAKE, "This session"))
            self.assertNotIn(FAKE, repr(store))
            self.assertEqual(os.environ["GEMINI_API_KEY"], "existing")
            self.assertNotIn("GEMINI_API_KEY", media_environment())
            with self.assertRaises(RuntimeError):
                store.set(FAKE, remember=True)
            store.clear_session()
            self.assertEqual(store.current(), ("existing", "Environment"))

    @patch.dict(os.environ, GEMINI_API_KEY="")
    def test_vault_is_opt_in_and_failure_does_not_save_to_disk(self):
        vault = Mock(CRED_PERSIST_LOCAL_MACHINE=2, CRED_TYPE_GENERIC=1)
        with patch.object(gemini_keys, "win32cred", vault), patch.object(gemini_keys, "CredentialError", OSError):
            store = KeyStore("isolated-test")
            store.set("session-"+FAKE)
            vault.CredWrite.assert_not_called()
            vault.CredWrite.side_effect = OSError(FAKE)
            with self.assertRaises(RuntimeError) as error:
                store.set(FAKE, remember=True)
            self.assertNotIn(FAKE, str(error.exception))
            self.assertEqual(store.current()[1], "This session")
            vault.CredWrite.side_effect = None
            store.set(FAKE, remember=True)
            written = vault.CredWrite.call_args.args[0]
            self.assertEqual(written["Persist"], 2)
            self.assertEqual(written["TargetName"], "isolated-test")
            vault.CredRead.return_value = {"CredentialBlob": FAKE.encode("utf-16-le")}
            self.assertEqual(store.current(), (FAKE, "Windows Credential Manager"))
            store.forget_windows()
            vault.CredDelete.assert_called_once_with("isolated-test", 1, 0)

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
        from decisions import request_batch
        from test_semantic import answer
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
class KeyDialogTests(unittest.TestCase):
    @patch.dict(os.environ, GEMINI_API_KEY=FAKE)
    def test_environment_requires_no_setup(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from key_dialog import KeyDialog
        app = QApplication.instance() or QApplication([])
        with patch.object(KeyStore, "_read_windows", side_effect=AssertionError("vault")):
            d = KeyDialog()
            self.assertIn("GEMINI_API_KEY", d.source.text())
            self.assertNotIn(FAKE, d.source.text())
            self.assertEqual(d.field.text(), "")
            self.assertTrue(d.remember.isHidden())
            self.assertTrue(d.remove.isHidden())
            d.close()
            app.processEvents()

    @patch.dict(os.environ, GEMINI_API_KEY="")
    def test_entry_and_removal_without_network(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QLineEdit
        from key_dialog import KeyDialog
        app = QApplication.instance() or QApplication([])
        store = KeyStore()
        with patch.object(gemini_keys, "win32cred", None), \
                patch.object(gemini_keys, "_file_key", return_value=(None, "No key configured")), \
                patch("google.genai.Client", side_effect=AssertionError("network")):
            d = KeyDialog(store=store)
            self.assertEqual(d.field.echoMode(), QLineEdit.Password)
            self.assertFalse(d.remember.isChecked())
            d.field.setText(FAKE)
            self.assertNotIn(FAKE, d.field.displayText())
            d.apply_btn.click()
            self.assertEqual(d.field.text(), "")
            self.assertEqual(store.current()[0], FAKE)
            d = KeyDialog(store=store)
            self.assertEqual(d.field.text(), "")
            self.assertNotIn(FAKE, d.source.text())
            d.remove.click()
            self.assertIsNone(store.current()[0])
            d.close()
            app.processEvents()

    def test_default_offline_and_worker_error_redaction(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from new_video import NewVideoDialog, PipelineJob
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
        with patch("new_video.process_video", side_effect=RuntimeError(FAKE)):
            job = PipelineJob(None, api_key=FAKE)
            job.run()
            self.assertNotIn(FAKE, job.error)
            self.assertIsNone(job._api_key)

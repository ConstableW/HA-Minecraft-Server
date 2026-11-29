#!/usr/bin/env python3
"""Failure recovery and separate local/Supervisor feedback for Admin saves."""
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from test_admin_grouped import ROOT, browser, handler, options_config


class AdminSaveAtomicTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="admin-save-", dir=scratch))
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.targets = {}
        self.originals = {}
        for name in ("OPTIONS_YAML", "RUNTIME_OPTIONS_YAML", "EFFECTIVE_OPTIONS_FILE", "SUPERVISOR_OPTIONS_FILE"):
            target = self.root / name / "options"
            target.parent.mkdir()
            original = b"# original \xff\r\n" + name.encode() + b"\n"
            target.write_bytes(original)
            self.targets[name] = target
            self.originals[target] = original
            self.stack.enter_context(patch.object(browser, name, target))
        self.stack.enter_context(patch.object(browser, "load_options_config_module", return_value=options_config))
        self.stack.enter_context(patch.dict(browser.os.environ, {"SUPERVISOR_TOKEN": "", "HASSIO_TOKEN": ""}))
        self.values = {"server_name": "Änderung", "enable_rcon": False}

    def assert_no_temporary_files(self):
        actual = {p for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(actual, {p for p in self.targets.values() if p.exists()})

    def assert_originals(self):
        for target, original in self.originals.items():
            self.assertEqual(target.read_bytes(), original)
        self.assert_no_temporary_files()

    def test_second_required_replace_rolls_back_all_targets_byte_for_byte(self):
        real_replace = browser.os.replace
        calls = []

        def replace(source, target):
            calls.append(target)
            if target == self.targets["EFFECTIVE_OPTIONS_FILE"]:
                raise OSError("second required target failed")
            real_replace(source, target)

        with patch.object(browser.os, "replace", side_effect=replace), \
                patch.object(browser, "update_supervisor_options") as supervisor:
            result = browser.write_options(self.values, raise_on_error=False)
        self.assertFalse(result["saved"])
        self.assertEqual(result["rollback_errors"], [])
        self.assertIn("second required target failed", result["reason"])
        self.assertEqual(calls[:3], list(self.targets.values())[:3])
        self.assertEqual(result["supervisor"]["status"], "not_attempted")
        supervisor.assert_not_called()
        self.assert_originals()

    def test_rollback_removes_previously_absent_targets(self):
        # Point the first two targets at new names; retain fixture files untouched.
        missing = [self.root / name / "new-options" for name in ("OPTIONS_YAML", "RUNTIME_OPTIONS_YAML")]
        real_replace = browser.os.replace

        def replace(source, target):
            if target == self.targets["EFFECTIVE_OPTIONS_FILE"]:
                raise OSError("required replace failed")
            real_replace(source, target)

        with patch.object(browser, "OPTIONS_YAML", missing[0]), \
                patch.object(browser, "RUNTIME_OPTIONS_YAML", missing[1]), \
                patch.object(browser.os, "replace", side_effect=replace):
            result = browser.write_options(self.values, raise_on_error=False)
        self.assertFalse(result["saved"])
        self.assertEqual(result["rollback_errors"], [])
        self.assertTrue(all(not path.exists() for path in missing))
        self.assert_originals()

    def test_last_serialization_failure_changes_no_file(self):
        real_writer = options_config.write_json

        def writer(path, values):
            real_writer(path, values)
            if path.parent == self.targets["SUPERVISOR_OPTIONS_FILE"].parent:
                raise TypeError("cannot serialize value")

        with patch.object(options_config, "write_json", side_effect=writer), \
                patch.object(browser.os, "replace") as replace, \
                patch.object(browser, "update_supervisor_options") as supervisor:
            result = browser.write_options(self.values, raise_on_error=False)
        self.assertFalse(result["saved"])
        self.assertIn("cannot serialize value", result["reason"])
        replace.assert_not_called()
        supervisor.assert_not_called()
        self.assert_originals()

    def test_all_targets_are_serialized_before_first_replace(self):
        real_replace = browser.os.replace
        replaced = []

        def replace(source, target):
            if not replaced:
                self.assertEqual(len(list(self.root.rglob("*.tmp"))), 4)
                for path, original in self.originals.items():
                    self.assertEqual(path.read_bytes(), original)
                for path in self.root.rglob("*.tmp"):
                    self.assertIn("server_name", path.read_text(encoding="utf-8"))
            self.assertEqual(Path(source).parent, target.parent)
            real_replace(source, target)
            replaced.append(target)

        with patch.object(browser.os, "replace", side_effect=replace):
            result = browser.write_options(self.values)
        self.assertTrue(result["saved"])
        self.assertCountEqual(replaced, self.targets.values())
        self.assertEqual(options_config.read_yaml(self.targets["OPTIONS_YAML"]), self.values)
        self.assertEqual(options_config.read_json(self.targets["EFFECTIVE_OPTIONS_FILE"]), self.values)
        self.assert_no_temporary_files()

    def test_optional_replace_failures_are_reported_and_required_files_saved(self):
        optional = {self.targets["RUNTIME_OPTIONS_YAML"], self.targets["SUPERVISOR_OPTIONS_FILE"]}
        real_replace = browser.os.replace

        def replace(source, target):
            if target in optional:
                raise OSError("optional read-only target")
            real_replace(source, target)

        with patch.object(browser.os, "replace", side_effect=replace):
            result = browser.write_options(self.values)
        self.assertTrue(result["saved"])
        self.assertEqual(len(result["optional_errors"]), 2)
        self.assertIn("Optionale Dateien nicht gespeichert", browser.admin_save_message(result))
        self.assertEqual(options_config.read_yaml(self.targets["OPTIONS_YAML"]), self.values)
        self.assertEqual(options_config.read_json(self.targets["EFFECTIVE_OPTIONS_FILE"]), self.values)
        for target in optional:
            self.assertEqual(target.read_bytes(), self.originals[target])
        self.assert_no_temporary_files()

    def test_optional_prepare_failure_is_reported(self):
        real_prepare = browser.prepare_options_file

        def prepare(writer, target, values):
            if target == self.targets["RUNTIME_OPTIONS_YAML"]:
                raise PermissionError("read-only directory")
            return real_prepare(writer, target, values)

        with patch.object(browser, "prepare_options_file", side_effect=prepare):
            result = browser.write_options(self.values)
        self.assertTrue(result["saved"])
        self.assertEqual(len(result["optional_errors"]), 1)
        self.assertIn("read-only directory", result["optional_errors"][0])
        self.assert_no_temporary_files()

    def test_legacy_caller_still_raises_on_required_failure(self):
        with patch.object(browser.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                browser.write_options(self.values)
        self.assert_originals()

    def test_supervisor_missing_token_and_unreachable_are_separate_from_save(self):
        for token, status, reason in (("", "no_token", "kein Token"), ("test-token", "unreachable", "offline")):
            with self.subTest(status=status), \
                    patch.dict(browser.os.environ, {"SUPERVISOR_TOKEN": token}), \
                    patch.object(browser.request, "urlopen", side_effect=browser.error.URLError("offline")) as urlopen:
                result = browser.write_options(self.values)
            self.assertTrue(result["saved"])
            self.assertEqual(result["supervisor"]["status"], status)
            self.assertIn(reason, result["supervisor"]["reason"])
            self.assertEqual(urlopen.call_count, 2 if token else 0)
            self.assert_no_temporary_files()

    def test_supervisor_fallback_success(self):
        response = Mock()
        response.__enter__ = Mock(return_value=Mock(status=200))
        response.__exit__ = Mock(return_value=False)
        with patch.dict(browser.os.environ, {"HASSIO_TOKEN": "legacy-token"}), \
                patch.object(browser.request, "urlopen", side_effect=[browser.error.URLError("first endpoint offline"), response]) as urlopen:
            result = browser.write_options(self.values)
        self.assertTrue(result["saved"])
        self.assertEqual(result["supervisor"], {"status": "applied", "reason": ""})
        self.assertEqual(urlopen.call_count, 2)

    def test_admin_html_reports_local_success_and_supervisor_failure(self):
        for token, reason in (("", "kein Token"), ("test-token", "&lt;offline&gt;")):
            with self.subTest(token=bool(token)), \
                    patch.dict(browser.os.environ, {"SUPERVISOR_TOKEN": token}), \
                    patch.object(browser.request, "urlopen", side_effect=browser.error.URLError("<offline>")), \
                    patch.object(browser, "load_options", return_value=options_config.PACKAGED_DEFAULTS.copy()), \
                    patch.object(browser, "status_payload", return_value={}), \
                    patch.object(browser, "read_autorefresh_disabled_until", return_value=0):
                instance = handler({"config_keys": "server_name", "server_name": "Changed"})
                instance.save_config()
                markup = instance.wfile.getvalue().decode()
            self.assertIn("<div class='message'>Speichern: Gespeichert.", markup)
            self.assertIn("Supervisor: nicht übernommen:", markup)
            self.assertIn(reason, markup)
            self.assertIn("Neustart", markup)
            self.assert_no_temporary_files()

    def test_admin_failure_does_not_change_password_cookie(self):
        instance = handler({"config_keys": "ingress_admin_password", "ingress_admin_password": "new-password"})
        instance.render_index = Mock()
        real_replace = browser.os.replace

        def replace(source, target):
            if target == self.targets["EFFECTIVE_OPTIONS_FILE"]:
                raise OSError("required failed")
            real_replace(source, target)

        with patch.object(browser, "load_options", return_value=options_config.PACKAGED_DEFAULTS.copy()), \
                patch.object(browser.os, "replace", side_effect=replace):
            instance.save_config()
        message = instance.render_index.call_args.args[0]
        self.assertIn("Speichern: Nicht gespeichert – nichts geändert", message)
        self.assertIn("required failed", message)
        self.assertIn("Supervisor: nicht übernommen: lokales Speichern fehlgeschlagen", message)
        self.assertNotIn("Neustart", message)
        self.assertNotIn("cookie_header", instance.render_index.call_args.kwargs)
        self.assert_originals()


if __name__ == "__main__":
    unittest.main()

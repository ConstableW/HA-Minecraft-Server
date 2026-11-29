#!/usr/bin/env python3
"""Admin grouping, scoped option updates, persistence and lazy tab rendering."""
import importlib
import io
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import ExitStack
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
# Resolve sibling imports explicitly, including when run directly by tests/run.sh.
sys.path.insert(0, str(LIB))
browser = importlib.import_module("plugin_browser")
options_config = importlib.import_module("options_config")

EXPECTED_GROUPS = {
    "Server": ["Grunddaten", "Spiel", "Software & Speicher", "Autostart & Autopause"],
    "Netzwerk": ["Bedrock / Geyser", "Playit-Tunnel", "MQTT", "RCON"],
    "Sicherheit": ["Anti-Xray", "Grim", "X-Ray-Verdacht", "Alarm-Ziele (RCON)"],
    "Daten": ["Backup-Auslöser", "Backup-Aufbewahrung"],
    "Zugang": ["Admin-Passwort & Nutzer", "Plugins & Browser"],
}


class FormParser(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.controls = []
        self.forms = []
        self.current_form = None
        self.groups = []
        self.nested = False
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.nested |= self.current_form is not None
            self.current_form = attrs.get("id", attrs.get("action"))
            self.forms.append(attrs)
        elif tag in {"input", "select", "button"}:
            self.controls.append((attrs.get("form", self.current_form), tag, attrs))
        elif tag == "section" and "data-group" in attrs:
            self.groups.append(attrs["data-group"])

    def handle_endtag(self, tag):
        if tag == "form":
            self.current_form = None


def handler(form=None):
    instance = browser.PluginBrowser.__new__(browser.PluginBrowser)
    body = urlencode(form or {}).encode()
    instance.headers = Message()
    instance.headers["Content-Length"] = str(len(body))
    instance.rfile = io.BytesIO(body)
    instance.wfile = io.BytesIO()
    instance.request_version = "HTTP/1.1"
    instance.requestline = "POST /save_config HTTP/1.1"
    instance.log_message = Mock()
    instance.is_admin = Mock(return_value=True)
    instance.is_ha_admin = Mock(return_value=False)
    instance.admin_user = Mock(return_value="")
    return instance


class AdminGroupedTests(unittest.TestCase):
    def test_exact_groups_and_every_field_once(self):
        actual = {}
        keys, ids = [], []
        for section, group_id, title, fields in browser.ADMIN_CONFIG_GROUPS:
            actual.setdefault(section, []).append(title)
            ids.append(group_id)
            keys.extend(fields)
        self.assertEqual(actual, EXPECTED_GROUPS)
        self.assertEqual(len(ids), len(set(ids)))
        # Both the explicit order and approved mockup have 16, despite the prose's 17.
        self.assertEqual(len(ids), 16)
        self.assertEqual(Counter(keys), Counter({key: 1 for key in browser.CONFIG_FORM_FIELDS}))

    def test_each_partial_group_only_changes_its_own_booleans(self):
        current = options_config.PACKAGED_DEFAULTS.copy()
        current.update({key: True for key in browser.BOOL_FIELDS})
        for _, group_id, _, keys in browser.ADMIN_CONFIG_GROUPS:
            with self.subTest(group=group_id):
                form = {"config_keys": ",".join(keys)}
                updates = browser.coerce_config_updates(form, current)
                self.assertEqual(updates, {key: False for key in keys if key in browser.BOOL_FIELDS})
                result = {**current, **updates}
                for key in browser.BOOL_FIELDS - set(keys):
                    self.assertIs(result[key], True)

    def test_explicit_empty_or_unknown_scope_does_not_clear_booleans(self):
        for scope in ("", " ", "unknown", "unknown,../../options"):
            self.assertEqual(browser.coerce_config_updates({"config_keys": scope, "enable_rcon": "false"}), {})

    def test_legacy_full_form_and_explicit_bool_values(self):
        self.assertIs(browser.coerce_config_updates({})["enable_rcon"], False)
        for raw, expected in (("on", True), ("true", True), ("false", False), ("off", False), ("0", False)):
            self.assertEqual(browser.coerce_config_updates({"config_keys": "enable_rcon", "enable_rcon": raw}), {"enable_rcon": expected})

    def test_unchanged_values_are_not_normalized_or_written(self):
        current = options_config.PACKAGED_DEFAULTS.copy()
        current.update(max_players=150, motd="  existing text  ", ingress_admin_password="keep-secret")
        form = {"config_keys": ",".join(browser.CONFIG_FORM_FIELDS)}
        for key in browser.CONFIG_FORM_FIELDS:
            value = current.get(key, "")
            if key in browser.SECRET_FIELDS:
                form[key] = ""
            elif key in browser.BOOL_FIELDS:
                if value:
                    form[key] = "on"
            else:
                form[key] = str(value)
        self.assertEqual(browser.coerce_config_updates(form, current), {})
        instance = handler(form)
        instance.render_index = Mock()
        with patch.object(browser, "load_options", return_value=current), patch.object(browser, "write_options") as write:
            instance.save_config()
        write.assert_not_called()
        self.assertIn("Keine Änderungen", instance.render_index.call_args.args[0])

    def test_save_preserves_other_options_and_unchecked_bool_becomes_false(self):
        current = {**options_config.PACKAGED_DEFAULTS, "mqtt_enabled": True, "enable_rcon": True, "custom_option": ["unchanged"]}
        instance = handler({"config_keys": "mqtt_enabled,mqtt_status_interval", "mqtt_status_interval": "45"})
        instance.render_index = Mock()
        result = {"saved": True, "optional_errors": [], "supervisor": {"status": "applied", "reason": ""}}
        with patch.object(browser, "load_options", return_value=current.copy()), patch.object(browser, "write_options", return_value=result) as write:
            instance.save_config()
        write.assert_called_once_with({**current, "mqtt_enabled": False, "mqtt_status_interval": 45}, raise_on_error=False)

    def test_save_is_still_admin_only(self):
        instance = handler({"config_keys": "server_name", "server_name": "Changed"})
        instance.is_admin.return_value = False
        instance.render_index = Mock()
        with patch.object(browser, "load_options", return_value={}), patch.object(browser, "write_options") as write:
            instance.save_config()
        write.assert_not_called()

    def test_rendered_groups_share_one_form_with_savebar(self):
        options = {**options_config.PACKAGED_DEFAULTS, "ingress_admin_password": "must-not-appear", "server_name": "<script>alert(1)</script>"}
        markup = browser.render_config_panel(options)
        parsed = FormParser(markup)
        self.assertFalse(parsed.nested)
        names = [attrs["name"] for owner, _, attrs in parsed.controls if owner == "admin-config" and attrs.get("name") in browser.CONFIG_FORM_FIELDS]
        self.assertEqual(Counter(names), Counter({key: 1 for key in browser.CONFIG_FORM_FIELDS}))
        self.assertEqual(parsed.groups, [item[1] for item in browser.ADMIN_CONFIG_GROUPS])
        radios = [attrs for _, _, attrs in parsed.controls if attrs.get("name") == "admin_group"]
        self.assertEqual([attrs["value"] for attrs in radios if "checked" in attrs], ["software"])
        for section, titles in EXPECTED_GROUPS.items():
            self.assertIn(f'>{section}</div>', markup)
            for title in titles:
                self.assertIn(browser.html.escape(title), markup)
        for label in ("Verwerfen", "Änderungen anzeigen", "Speichern"):
            self.assertIn(f'>{label}</button>', markup)
        scope = next(attrs["value"] for _, _, attrs in parsed.controls if attrs.get("name") == "config_keys")
        self.assertEqual(set(scope.split(',')), set(browser.CONFIG_FORM_FIELDS))
        self.assertFalse(any("disabled" in attrs for _, _, attrs in parsed.controls))
        self.assertNotIn("must-not-appear", markup)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", markup)


class AtomicOptionsTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="admin-options-", dir=scratch))

    def test_all_option_files_replaced_atomically(self):
        targets = {name: self.root / name for name in ("OPTIONS_YAML", "RUNTIME_OPTIONS_YAML", "EFFECTIVE_OPTIONS_FILE", "SUPERVISOR_OPTIONS_FILE")}
        values = {"enable_rcon": False, "server_name": "Änderung"}
        real_replace = browser.os.replace
        replacements = []

        def replace(source, target):
            self.assertEqual(Path(source).parent, Path(target).parent)
            self.assertEqual(Path(target).read_text(), "original")
            self.assertIn("server_name", Path(source).read_text(encoding="utf-8"))
            replacements.append(target)
            real_replace(source, target)

        with ExitStack() as stack:
            for name, target in targets.items():
                target.write_text("original")
                stack.enter_context(patch.object(browser, name, target))
            stack.enter_context(patch.object(browser, "load_options_config_module", return_value=options_config))
            stack.enter_context(patch.object(browser.os, "replace", side_effect=replace))
            supervisor = stack.enter_context(patch.object(browser, "update_supervisor_options"))
            browser.write_options(values)
        self.assertCountEqual(replacements, targets.values())
        supervisor.assert_called_once_with(values)
        self.assertEqual(options_config.read_yaml(targets["OPTIONS_YAML"]), values)
        self.assertEqual(options_config.read_json(targets["EFFECTIVE_OPTIONS_FILE"]), values)

    def test_failed_serialization_or_replace_preserves_original(self):
        for failure in ("serialize", "replace"):
            with self.subTest(failure=failure):
                target = self.root / failure
                target.write_text("original")

                def writer(path, values):
                    path.write_text("partial")
                    if failure == "serialize":
                        raise OSError("serialization failed")

                with patch.object(browser.os, "replace", side_effect=OSError("replace failed")):
                    with self.assertRaises(OSError):
                        browser.atomic_write_options_file(writer, target, {})
                self.assertEqual(target.read_text(), "original")


class SelectedTabTests(unittest.TestCase):
    def test_only_selected_tab_renderers_run(self):
        expected = {
            "dashboard": {"render_security_panel", "render_bedrock_panel", "render_playit_panel", "render_player_user_panel"},
            "players": {"render_player_intelligence_panel"},
            "rights": {"render_permissions_panel"},
            "challenges": {"render_challenges_panel"},
            "security": {"render_security_panel"},
            "alerts": {"render_security_alerts_panel"},
            "kickconfig": {"render_kickconfig_panel"},
            "systemmessages": {"render_systemmessages_panel"},
            "backup": {"render_backup_panel"},
            "worlds": {"render_worlds_panel"},
            "admin": {"render_admin_gate", "render_config_panel"},
            "plugins": set(), "mods": set(),
        }
        renderers = set().union(*expected.values(), {"render_player_admin_panel", "render_autorefresh_panel"})
        for tab, selected in expected.items():
            with self.subTest(tab=tab), ExitStack() as stack:
                root = Mock()
                root.glob.return_value = []
                stack.enter_context(patch.object(browser, "folder_dir", return_value=root))
                stack.enter_context(patch.object(browser, "FOLDERS", {"plugins": root, "mods": root}))
                stack.enter_context(patch.object(browser, "load_options", return_value=options_config.PACKAGED_DEFAULTS.copy()))
                stack.enter_context(patch.object(browser, "status_payload", return_value={"control_state": "starting"}))
                stack.enter_context(patch.object(browser, "read_autorefresh_disabled_until", return_value=0))
                mocks = {name: stack.enter_context(patch.object(browser, name, return_value=name)) for name in renderers}
                instance = handler()
                instance.render_index(tab=tab)
                self.assertEqual({name for name, mock in mocks.items() if mock.called}, selected)
                self.assertEqual(root.glob.called, tab in {"plugins", "mods"})
                self.assertEqual(root.mkdir.called, tab in {"plugins", "mods"})
                if tab == "admin":
                    self.assertNotIn(b'http-equiv="refresh"', instance.wfile.getvalue())

    def test_admin_login_gate_stays_outside_config_form(self):
        with patch.object(browser, "load_options", return_value={"ingress_admin_password": "password"}), \
                patch.object(browser, "status_payload", return_value={}), \
                patch.object(browser, "read_autorefresh_disabled_until", return_value=0):
            for admin in (True, False):
                instance = handler()
                instance.is_admin.return_value = admin
                instance.render_index(tab="admin")
                markup = instance.wfile.getvalue().decode()
                parsed = FormParser(markup)
                self.assertFalse(parsed.nested)
                self.assertEqual('id="admin-config"' in markup, admin)
                if admin:
                    self.assertTrue(any(owner == "admin-logout" and tag == "button" for owner, tag, _ in parsed.controls))
                else:
                    self.assertIn('./admin_login', markup)


if __name__ == "__main__":
    unittest.main()

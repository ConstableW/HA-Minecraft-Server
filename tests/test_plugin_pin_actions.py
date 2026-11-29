"""Offline regressions for shared pin actions, disabled JARs and settings forms."""
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import test_plugin_pins_ui as ui
from plugin_jar_fixtures import jar_bytes

pins = ui.pins


class PinActions(unittest.TestCase):
    def setUp(self):
        scratch = ui.ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.data = Path(tempfile.mkdtemp(prefix="pin-actions-", dir=scratch))
        for target in (patch.object(pins, "log"), patch.object(pins, "open_source", side_effect=AssertionError("no network"))):
            target.start()
            self.addCleanup(target.stop)

    def put(self, relative, content):
        path = self.data / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def pin(self, pid, version=None):
        pin = dict(next(p for p in pins.PINS if p["id"] == pid))
        body = jar_bytes(pid, version or pin["version"])
        pin["hash"] = hashlib.new(pin["hash_algorithm"], body).hexdigest()
        return pin, body

    def run_pin(self, pin, body):
        return pins.ensure_pins(self.data, pins=[pin], bedrock=True, grim=True, fetch=lambda url: body)[pin["id"]]

    def test_renamed_jars_match_internal_names_for_all_plugins(self):
        for pid in pins.ORDER:
            with self.subTest(pid=pid):
                pin, body = self.pin(pid)
                old = self.put("plugins/arbitrary-" + pid + ".jar", jar_bytes(pid, "2.9.9"))
                self.assertEqual(pins.installed_info(self.data, pid)[0], "2.9.9")
                self.assertEqual(self.run_pin(pin, body), "installed")
                self.assertFalse(old.exists())
                self.assertEqual(pins.installed_info(self.data, pid)[0], pin["version"])
                self.assertEqual(len(pins.matching_files(self.data / "plugins", pin)), 1)

    def test_jar_version_wins_over_filename_and_record_even_for_geyser(self):
        pin, body = self.pin("geyser-spigot", "2.12.1-SNAPSHOT (b1313-test)")
        self.assertEqual(self.run_pin(pin, body), "installed")
        self.assertEqual(pins.installed_info(self.data, pin["id"])[0], "2.12.1-SNAPSHOT (b1313-test)")
        self.put("plugins/packetevents-spigot-9.9.9.jar", jar_bytes("packetevents", "2.14.0"))
        self.assertEqual(pins.installed_info(self.data, "packetevents")[0], "2.14.0")

    def test_foreign_identity_is_never_replaced_by_filename(self):
        pin, body = self.pin("geyser-spigot")
        foreign = self.put("plugins/Geyser-Spigot.jar", jar_bytes("SomeOtherPlugin", "1.0.0"))
        before = foreign.read_bytes()
        self.assertEqual(pins.installed_info(self.data, pin["id"]), (None, None))
        self.assertEqual(self.run_pin(pin, body), "failed")
        self.assertEqual(foreign.read_bytes(), before)

    def test_correct_hash_with_wrong_identity_is_rejected(self):
        pin, _ = self.pin("floodgate")
        content = jar_bytes("other", "2.2.5")
        pin["hash"] = hashlib.sha256(content).hexdigest()
        self.assertEqual(self.run_pin(pin, content), "failed")
        self.assertFalse((self.data / "plugins" / pin["filename"]).exists())

    def test_disabled_suffix_and_service_directory_preserve_state_and_replace_old(self):
        root = self.data
        for pid in pins.ORDER:
            for index, location in enumerate(("plugins/renamed.jar.disabled", "plugins-disabled/uuid-old.jar")):
                with self.subTest(pid=pid, location=location):
                    # Separate root: each run starts from precisely this disabled state.
                    self.data = root / (pid + str(index))
                    pin, body = self.pin(pid)
                    old = self.put(location, jar_bytes(pid, "2.0.0"))
                    self.assertEqual(pins.installed_info(self.data, pid)[0], "2.0.0")
                    self.assertEqual(self.run_pin(pin, body), "installed")
                    self.assertFalse(old.exists())
                    target = self.data / "plugins-disabled" / pin["filename"]
                    self.assertEqual(target.read_bytes(), body)
                    self.assertEqual(pins.installed_info(self.data, pid)[0], pin["version"])
                    row = next(r for r in pins.status_rows(self.data) if r["id"] == pid)
                    self.assertTrue(row["disabled"])
                    self.assertTrue(row["installed_present"])
                    self.assertFalse(list((self.data / "plugins").glob("*.jar")))
                    self.assertEqual(self.run_pin(pin, body), "present")
                    self.assertEqual(pins.matching_files(self.data / "plugins", pin), [target])

    def test_registry_marker_preserved_hash_refreshed_and_explicit_restore_works(self):
        for pid in pins.ORDER:
            with self.subTest(pid=pid):
                pin, body = self.pin(pid)
                old = jar_bytes(pid, "2.0.0")
                self.put("plugins-disabled/uuid-" + pid + ".jar", old)
                state = self.data / "plugin-service"
                registry = pins.read_json(state / "registry.json", {})
                registry[pid] = {"id": pid, "name": pid, "user_disabled": True, "enabled": False,
                                 "sha512": hashlib.sha512(old).hexdigest()}
                pins.atomic_write_json(state / "registry.json", registry)
                self.assertEqual(self.run_pin(pin, body), "installed")
                record = pins.read_json(state / "registry.json", {})[pid]
                self.assertTrue(record["user_disabled"])
                self.assertEqual(record["sha512"], hashlib.sha512(body).hexdigest())
                self.assertFalse(pins._service.restore(self.data, pid))
                self.assertTrue(pins._service.restore(self.data, pid, explicit=True))

    def test_pending_disable_and_same_named_duplicates_do_not_reactivate(self):
        pin, body = self.pin("geyser-spigot")
        active = self.put("plugins/Geyser-Spigot.jar", jar_bytes("geyser-spigot", "2.0.0"))
        self.put("plugins-disabled/Geyser-Spigot.jar", jar_bytes("geyser-spigot", "2.1.0"))
        pins._service.disable(self.data, "geyser-spigot")
        self.assertEqual(self.run_pin(pin, body), "installed")
        self.assertFalse(active.exists())
        self.assertEqual(len(pins.matching_files(self.data / "plugins", pin)), 1)
        self.assertTrue(pins._service.status(self.data, "geyser-spigot")["user_disabled"])
        self.assertEqual(len(list((self.data / pins.BACKUP_DIR_NAME).glob("*"))), 2)

    def test_bad_download_keeps_disabled_old_file_and_marker(self):
        pin, _ = self.pin("floodgate")
        old = self.put("plugins-disabled/uuid.jar", jar_bytes("floodgate", "2.2.4"))
        pins._service.disable(self.data, "floodgate")
        self.assertEqual(self.run_pin(pin, b"tampered"), "failed")
        self.assertTrue(old.exists())
        self.assertTrue(pins._service.status(self.data, "floodgate")["user_disabled"])
        self.assertFalse(list((self.data / "plugins").glob("*.jar")))

    def test_correct_active_file_with_disable_marker_moves_offline(self):
        pin, body = self.pin("floodgate")
        old = self.put("plugins/" + pin["filename"], body)
        pins._service.disable(self.data, "floodgate")
        def offline(url):
            raise AssertionError("Already verified local bytes must not be downloaded")
        result = pins.ensure_pins(self.data, pins=[pin], bedrock=True, fetch=offline)
        self.assertEqual(result["floodgate"], "installed")
        self.assertFalse(old.exists())
        self.assertEqual((self.data / "plugins-disabled" / pin["filename"]).read_bytes(), body)

    def test_active_file_wins_over_old_service_archive(self):
        pin, body = self.pin("geyser-spigot")
        self.put("plugins/Geyser-Spigot.jar", body)
        old = self.put("plugins-disabled/uuid-old.jar", jar_bytes("geyser-spigot", "2.0.0"))
        self.assertEqual(pins.installed_info(self.data, pin["id"])[0], pin["version"])
        self.assertEqual(self.run_pin(pin, body), "present")
        self.assertFalse(old.exists())
        self.assertFalse(pins.disabled_state(self.data, pin["id"], pins.matching_files(self.data / "plugins", pin)))

    def test_all_sources_sort_numerically_and_exclude_prereleases(self):
        versions = ("2.9.9", "2.14.0", "2.10.1", "3.0.0-rc.1", "9.0.0-SNAPSHOT")
        api = ui.FakeApi(geyser=versions, floodgate=versions, packetevents=versions)
        pins.run_check(self.data, api)
        for row in pins.status_rows(self.data):
            self.assertEqual(row["versions"], ["2.14.0", "2.10.1", "2.9.9"])
            self.assertEqual(row["latest_version"], "2.14.0")
            self.assertEqual(row["action"], "install")
            self.assertEqual(row["action_plugin"], row["id"])

    def test_shared_action_states_and_downgrade(self):
        for pid in pins.ORDER:
            pin, body = self.pin(pid)
            path = self.put("plugins/" + pin["filename"], body)
            row = next(r for r in pins.status_rows(self.data) if r["id"] == pid)
            self.assertEqual(row["action"], "none")
            path.write_bytes(jar_bytes(pid, pin["version"] + ".0"))
            row = next(r for r in pins.status_rows(self.data) if r["id"] == pid)
            self.assertEqual(row["action"], "none")
            self.assertNotEqual(row["status"], "differs")
            path.write_bytes(jar_bytes(pid, "1.0.0"))
            self.assertEqual(next(r for r in pins.status_rows(self.data) if r["id"] == pid)["action"], "update")
            path.write_bytes(jar_bytes(pid, "99.0.0"))
            row = next(r for r in pins.status_rows(self.data) if r["id"] == pid)
            self.assertEqual(row["action"], "switch")
            self.assertEqual(row["action_request"], "install")
            self.assertEqual(row["action_version"], pin["version"])


class BrowserActions(ui.UiBase):
    def test_same_endpoints_for_all_three_plugins(self):
        with patch.object(self.mod, "http_json", ui.FakeApi()):
            self.act("check")
            for pid in self.mod.ORDER:
                version = self.mod.builtin_entry(pid)["version"]
                self.act("select", plugin=pid, version=version)
                self.act("update", plugin=pid)
                self.assertIn(pid, self.mod.load_override(self.data))
                self.act("reset", plugin=pid)
                self.assertNotIn(pid, self.mod.load_override(self.data))
                self.act("install", plugin=pid)
                effective = next(pin for pin in self.mod.effective_pins(self.data) if pin["id"] == pid)
                self.assertEqual(effective["hash"], self.mod.builtin_entry(pid)["hash"])
                self.assertIn("installiert", self.messages[-1][0])

    def test_install_requires_admin_and_rejects_unknown_plugin(self):
        self.assertIn("fehlgeschlagen", self.act("install", plugin="evil")[0])
        self.admin = False
        self.assertIn("nur im Adminmodus", self.act("install", plugin="floodgate")[0])
        self.assertEqual(self.mod.load_override(self.data), {})

    def test_read_only_json_endpoint(self):
        self.handler.path = "/api/plugin-pins"
        sent = []
        self.handler.send_json = lambda payload: sent.append(payload)
        self.handler.do_GET()
        self.assertEqual([row["id"] for row in sent[0]["plugins"]], list(self.mod.ORDER))
        self.assertTrue(sent[0]["settings"]["backup_before_update"])
        self.assertEqual(self.data_files(), [])

    def test_real_form_parser_keeps_checked_and_unchecks_only_own_form(self):
        parser = ui.load_plugin_browser(self.data).parse_urlencoded_form
        self.pb.parse_urlencoded_form = parser
        for raw in ("true", "on", "1", "false", "off", "0"):
            fields = {"settings_form": "plugin_pins", "check_interval": "weekly", "auto_update": "off",
                      "backup_before_update": raw}
            body = urlencode(fields).encode()
            self.handler.headers = {"Content-Length": str(len(body))}
            self.handler.rfile = io.BytesIO(body)
            self.handler.plugin_pins_action("settings")
            self.assertEqual(self.mod.load_settings(self.data)["backup_before_update"], raw in {"true", "on", "1"})
        self.pb.parse_urlencoded_form = lambda handler: dict(self.form)
        self.act("settings", backup_before_update="true")
        for fields in ({}, {"folder": "plugins"}, {"check_interval": "daily", "auto_update": "off"}):
            self.act("settings", **fields)
            self.assertTrue(self.mod.load_settings(self.data)["backup_before_update"])
        self.act("settings", settings_form="plugin_pins", check_interval="daily", auto_update="off")
        self.assertFalse(self.mod.load_settings(self.data)["backup_before_update"])

    def test_folder_upload_route_does_not_save_plugin_settings(self):
        self.handler.path = "/upload?folder=plugins"
        with patch.object(self.handler, "upload") as upload, patch.object(self.mod, "save_settings") as save:
            self.handler.do_POST()
        upload.assert_called_once_with("plugins")
        save.assert_not_called()
        self.assertTrue(self.mod.load_settings(self.data)["backup_before_update"])

    def test_settings_render_retains_marker_and_checked_state(self):
        self.act("settings", check_interval="weekly")
        page = self.pb.render_plugin_pins_panel({}, True)
        self.assertIn('name="settings_form" value="plugin_pins"', page)
        self.assertIn('name="backup_before_update" value="true" checked', page)

    def test_saved_message_appears_once_in_complete_page(self):
        self.handler.headers = {}
        self.handler.wfile = io.BytesIO()
        with patch.object(self.pb, "status_payload", return_value={}), \
             patch.object(self.pb, "read_autorefresh_disabled_until", return_value=0), \
             patch.object(self.handler, "send_response"), patch.object(self.handler, "send_header"), \
             patch.object(self.handler, "end_headers"):
            self.pb.PluginBrowser.render_index(self.handler, "Einstellungen gespeichert.", tab="plugins")
        self.assertEqual(self.handler.wfile.getvalue().decode().count("Einstellungen gespeichert."), 1)


if __name__ == "__main__":
    unittest.main()

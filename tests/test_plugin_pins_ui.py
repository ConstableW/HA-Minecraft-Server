#!/usr/bin/env python3
"""Tests fuer die Plugin-Versionen (Datendatei, Override, Pruefung, Status, Oberflaeche). Kein Netz: Quell-APIs sind gemockt."""
import hashlib
from plugin_jar_fixtures import jar_bytes
import importlib.util
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft"
sys.path.insert(0, str(LIB))
_spec = importlib.util.spec_from_file_location("plugin_pins_ui_under_test", LIB / "plugin_pins.py")
pins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pins)

GEY = "https://download.geysermc.org/v2/projects/"
NOW = 1_800_000_000.0
BEDROCK = {"bedrock": True, "grim": False}


def geyser_entry(pid="geyser-spigot", version="2.12.0", build="1200", body=jar_bytes("Geyser-Spigot", "2.12.0")):
    project = pins.META[pid]["project"]
    return {
        "version": version, "build": build,
        "url": f"{GEY}{project}/versions/{version}/builds/{build}/downloads/spigot",
        "filename": pins.META[pid]["filename"], "hash_algorithm": "sha256", "hash": hashlib.sha256(body).hexdigest(),
    }


class FakeApi:
    """Nachbildung der GeyserMC- und Modrinth-APIs; zaehlt die Aufrufe."""

    def __init__(self, geyser=("2.12.0", "2.12.1", "2.12.2"), floodgate=("2.2.5",), packetevents=("2.14.0",),
                 offline=False, nohash=False):
        self.geyser, self.floodgate, self.packetevents = geyser, floodgate, packetevents
        self.offline, self.nohash, self.calls = offline, nohash, []

    @staticmethod
    def sha(project, version):
        return hashlib.sha256(f"{project}-{version}".encode()).hexdigest()

    def __call__(self, url):
        self.calls.append(url)
        if self.offline:
            raise urllib.error.URLError("offline")
        for project, versions in (("geyser", self.geyser), ("floodgate", self.floodgate)):
            if url == f"{GEY}{project}":
                return {"project_id": project, "versions": list(versions) + ["2.99.0-SNAPSHOT"]}
            for version in versions:
                if url == f"{GEY}{project}/versions/{version}/builds":
                    if self.nohash:
                        return {"builds": [{"build": 7, "downloads": {"spigot": {"name": "x"}}}]}
                    return {"builds": [
                        {"build": 5, "downloads": {"spigot": {"sha256": "0" * 64}}},
                        {"build": 7, "downloads": {"spigot": {"sha256": self.sha(project, version)}}},
                    ]}
        if url.startswith("https://api.modrinth.com/v2/project/HYKaKraK/version?"):
            releases = []
            for version in self.packetevents:
                vid = ("pe" + version.replace(".", "")).ljust(6, "0")
                name = f"packetevents-spigot-{version}.jar"
                releases.append({
                    "id": vid, "version_number": version + "+spigot", "version_type": "release", "loaders": ["paper", "spigot"],
                    "files": [{"url": f"https://cdn.modrinth.com/data/HYKaKraK/versions/{vid}/{name}", "filename": name,
                               "primary": True, "hashes": {"sha512": hashlib.sha512(name.encode()).hexdigest()}}],
                })
            return releases
        raise AssertionError("unerwartete URL: " + url)


class Base(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self._tmp.cleanup)
        self.data = Path(self._tmp.name)
        log = patch.object(pins, "log")
        self.log = log.start()
        self.addCleanup(log.stop)

    def write_override(self, mapping):
        (self.data / pins.OVERRIDE_NAME).write_text(json.dumps(mapping), encoding="utf-8")

    def row(self, pid):
        return next(row for row in pins.status_rows(self.data) if row["id"] == pid)

    def check(self, api=None, now=NOW):
        return pins.run_check(self.data, api or FakeApi(), now)


class DataFileTests(Base):
    def test_builtin_values_come_from_json_unchanged(self):
        by_id = {pin["id"]: pin for pin in pins.PINS}
        self.assertEqual([pin["id"] for pin in pins.PINS], ["geyser-spigot", "floodgate", "packetevents"])
        self.assertEqual((by_id["geyser-spigot"]["version"], by_id["geyser-spigot"]["build"]), ("2.12.1", "1313"))
        self.assertEqual(by_id["geyser-spigot"]["hash"], "43144c55ba4836e7c1debe1950441b9562800f3d21d77836314879a08c5f9cce")
        self.assertEqual((by_id["floodgate"]["version"], by_id["floodgate"]["build"]), ("2.2.5", "141"))
        self.assertEqual(by_id["floodgate"]["hash"], "21570aff9ce17d6983928e8552777760e1ede5050026b04c686b0ae112e6fd7e")
        self.assertEqual((by_id["packetevents"]["version"], by_id["packetevents"]["hash_algorithm"]), ("2.14.0", "sha512"))
        self.assertEqual(by_id["packetevents"]["filename"], "packetevents-spigot-2.14.0.jar")
        raw = json.loads((LIB / "plugin_pins.json").read_text(encoding="utf-8"))
        self.assertEqual(set(raw), set(pins.ORDER))

    def test_bump_is_only_a_json_change(self):
        raw = json.loads((LIB / "plugin_pins.json").read_text(encoding="utf-8"))
        raw["geyser-spigot"] = geyser_entry(version="2.12.2", build="1400", body=b"NEW")
        path = self.data / "pins.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        loaded = {pin["id"]: pin for pin in pins.load_builtin(path)}
        self.assertEqual(loaded["geyser-spigot"]["version"], "2.12.2")
        self.assertEqual(loaded["geyser-spigot"]["old_patterns"], pins.META["geyser-spigot"]["old_patterns"])

    def test_invalid_builtin_file_is_rejected(self):
        path = self.data / "pins.json"
        path.write_text(json.dumps({"geyser-spigot": geyser_entry()}), encoding="utf-8")
        with self.assertRaises(ValueError):
            pins.load_builtin(path)


class ValidationTests(Base):
    def test_redirect_cannot_escape_source_hosts(self):
        req = pins.urllib.request.Request(geyser_entry()["url"])
        redirect = pins.SourceRedirectHandler()
        for url in ("https://evil.example/a.jar", "http://download.geysermc.org/a.jar",
                    "https://cdn.modrinth.com:8443/a.jar", "https://user@cdn.modrinth.com/a.jar"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                redirect.redirect_request(req, None, 302, "Found", {}, url)
        target = "https://download.geysermc.org/allowed.jar"
        self.assertEqual(redirect.redirect_request(req, None, 302, "Found", {}, target).full_url, target)

    def test_network_reads_use_timeout_and_validated_opener(self):
        from unittest.mock import MagicMock
        for operation, body, timeout in ((pins.http_json, b'{}', pins.FETCH_TIMEOUT),
                                         (pins._remote_bytes, b'jar', 30)):
            opener = MagicMock()
            opener.open.return_value.__enter__.return_value.read.return_value = body
            with patch.object(pins.urllib.request, "build_opener", return_value=opener) as factory:
                operation(geyser_entry()["url"])
            self.assertIsInstance(factory.call_args.args[0], pins.SourceRedirectHandler)
            self.assertEqual(opener.open.call_args.kwargs["timeout"], timeout)

    def test_version_injection_attempts_rejected(self):
        for version in ("2.12.1/../../x", "2.12.1;rm -rf /", "abc", "2", "1.2.3.4.5", "2.12.1\n", "", "latest", "2.12.1-SNAPSHOT"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                pins.validate_entry("geyser-spigot", dict(geyser_entry(), version=version))

    def test_build_and_filename_injection_rejected(self):
        for build in ("../1", "1;ls", "", "12345678901"):
            with self.subTest(build=build), self.assertRaises(ValueError):
                pins.validate_entry("geyser-spigot", dict(geyser_entry(), build=build))
        for name in ("../evil.jar", "a/b.jar", "Geyser-Spigot.jar.exe", "other.jar"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                pins.validate_entry("geyser-spigot", dict(geyser_entry(), filename=name))

    def test_foreign_hosts_and_urls_rejected(self):
        good = geyser_entry()
        for url in (
            good["url"].replace("download.geysermc.org", "evil.example.com"),
            good["url"].replace("https://", "http://"),
            good["url"].replace("download.geysermc.org", "download.geysermc.org@evil.example.com"),
            good["url"].replace("download.geysermc.org", "download.geysermc.org:8443"),
            good["url"] + "?x=1",
            good["url"] + "#frag",
            "https://cdn.modrinth.com/data/HYKaKraK/versions/abcdefgh/Geyser-Spigot.jar",
            good["url"].replace("/builds/1200/", "/builds/1201/"),
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                pins.validate_entry("geyser-spigot", dict(good, url=url))

    def test_modrinth_entry_rules(self):
        good = {"version": "2.14.1", "build": "modrinth:pe2141", "filename": "packetevents-spigot-2.14.1.jar",
                "url": "https://cdn.modrinth.com/data/HYKaKraK/versions/pe2141/packetevents-spigot-2.14.1.jar",
                "hash_algorithm": "sha512", "hash": "a" * 128}
        self.assertEqual(pins.validate_entry("packetevents", good)["version"], "2.14.1")
        for change in ({"hash": "a" * 64}, {"hash_algorithm": "sha256"}, {"build": "modrinth:../x"},
                       {"url": good["url"].replace("cdn.modrinth.com", "evil.example.com")},
                       {"filename": "packetevents-velocity-2.14.1.jar"}, {"version": "2.14.2"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                pins.validate_entry("packetevents", dict(good, **change))

    def test_missing_or_bad_hash_rejected(self):
        for value in ("", "xyz", "A" * 10, None, "g" * 64):
            with self.subTest(value=value), self.assertRaises(ValueError):
                pins.validate_entry("geyser-spigot", dict(geyser_entry(), hash=value))

    def test_only_fixed_plugin_names(self):
        for name in ("evil", "../geyser-spigot", "", None, "GEYSER-SPIGOT"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    pins.validate_entry(name, geyser_entry())
                with self.assertRaises(ValueError):
                    pins.reset_override(self.data, name)
                with self.assertRaises(ValueError):
                    pins.choose_version(self.data, name, "2.12.0")
                with self.assertRaises(ValueError):
                    pins.update_to_latest(self.data, name)
        self.assertFalse((self.data / pins.OVERRIDE_NAME).exists())


class OverrideTests(Base):
    def test_override_takes_precedence(self):
        self.write_override({"geyser-spigot": geyser_entry()})
        effective = {pin["id"]: pin for pin in pins.effective_pins(self.data)}
        self.assertEqual((effective["geyser-spigot"]["version"], effective["geyser-spigot"]["source"]), ("2.12.0", "override"))
        self.assertEqual(effective["floodgate"]["source"], "builtin")

    def test_invalid_override_is_ignored(self):
        broken = {
            "geyser-spigot": dict(geyser_entry(), hash=""),
            "floodgate": dict(geyser_entry("floodgate", "2.2.4", "100"), url="https://evil.example.com/x.jar"),
            "packetevents": {"version": "../../x"},
            "unknown": geyser_entry(),
        }
        self.write_override(broken)
        ignored = []
        effective = {pin["id"]: pin for pin in pins.effective_pins(self.data, ignored)}
        self.assertEqual(sorted(ignored), ["floodgate", "geyser-spigot", "packetevents"])
        self.assertEqual({pid: pin["source"] for pid, pin in effective.items()}, {pid: "builtin" for pid in pins.ORDER})
        self.assertEqual(effective["geyser-spigot"]["version"], "2.12.1")

    def test_unreadable_override_file_is_ignored(self):
        (self.data / pins.OVERRIDE_NAME).write_text("{kaputt", encoding="utf-8")
        self.assertEqual(pins.load_override(self.data), {})
        (self.data / pins.OVERRIDE_NAME).write_text("[]", encoding="utf-8")
        self.assertEqual(pins.load_override(self.data), {})

    def test_write_is_atomic_and_reset_removes_entry(self):
        pins.set_override(self.data, "geyser-spigot", geyser_entry())
        self.assertEqual(sorted(p.name for p in self.data.iterdir()), [pins.OVERRIDE_NAME])  # keine Temp-Dateien
        self.assertEqual(json.loads((self.data / pins.OVERRIDE_NAME).read_text())["geyser-spigot"]["version"], "2.12.0")
        pins.reset_override(self.data, "geyser-spigot")
        self.assertNotIn("geyser-spigot", json.loads((self.data / pins.OVERRIDE_NAME).read_text()))
        self.assertEqual({pin["id"]: pin["source"] for pin in pins.effective_pins(self.data)}["geyser-spigot"], "builtin")

    def test_choosing_builtin_version_removes_override(self):
        pins.set_override(self.data, "geyser-spigot", geyser_entry())
        pins.set_override(self.data, "geyser-spigot", pins.builtin_entry("geyser-spigot"))
        self.assertEqual(pins.load_override(self.data), {})

    def test_set_override_validates(self):
        with self.assertRaises(ValueError):
            pins.set_override(self.data, "geyser-spigot", dict(geyser_entry(), hash=""))
        self.assertFalse((self.data / pins.OVERRIDE_NAME).exists())


class PatchLogicTests(unittest.TestCase):
    def test_patch_only(self):
        self.assertTrue(pins.is_patch_update("2.12.1", "2.12.2"))
        self.assertTrue(pins.is_patch_update("2.2.5", "2.2.10"))
        self.assertFalse(pins.is_patch_update("2.12.1", "2.13.0"))
        self.assertFalse(pins.is_patch_update("2.12.1", "3.0.0"))
        self.assertFalse(pins.is_patch_update("2.12.1", "2.12.1"))
        self.assertFalse(pins.is_patch_update("2.12.2", "2.12.1"))
        self.assertFalse(pins.is_patch_update("2.12.1", "kaputt"))
        self.assertFalse(pins.is_patch_update("2.12.1", "2.12.1.1"))

    def test_newer_compares_numerically(self):
        self.assertTrue(pins.is_newer("2.12.10", "2.12.9"))
        self.assertFalse(pins.is_newer("2.9.0", "2.12.0"))


class CheckTests(Base):
    def test_simultaneous_scheduled_checks_only_fetch_once(self):
        api = FakeApi()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: pins.maybe_check(self.data, api, NOW), range(4)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(self.log.call_count, 1)

    def test_check_caches_result_with_hashes_and_logs_once(self):
        result = self.check()
        self.assertEqual(self.log.call_count, 1)
        cache = pins.load_check(self.data)
        self.assertEqual(cache["checked_at"], NOW)
        geyser = cache["plugins"]["geyser-spigot"]
        self.assertTrue(geyser["ok"])
        self.assertEqual(geyser["versions"], ["2.12.2", "2.12.1", "2.12.0"])  # SNAPSHOT gefiltert
        self.assertEqual(geyser["latest"]["version"], "2.12.2")
        self.assertEqual(geyser["latest"]["build"], "7")
        self.assertEqual(geyser["latest"]["hash"], FakeApi.sha("geyser", "2.12.2"))
        self.assertEqual(result["plugins"]["packetevents"]["latest"]["hash_algorithm"], "sha512")
        self.assertEqual(pins.load_check(self.data)["plugins"]["floodgate"]["latest"]["version"], "2.2.5")

    def test_check_is_read_only_on_apis_and_keeps_plugins_untouched(self):
        (self.data / "plugins").mkdir()
        jar = self.data / "plugins" / "Geyser-Spigot.jar"
        jar.write_bytes(b"X")
        api = FakeApi()
        self.check(api)
        self.assertTrue(all(url.startswith(("https://download.geysermc.org/", "https://api.modrinth.com/")) for url in api.calls))
        self.assertEqual(jar.read_bytes(), b"X")
        self.assertFalse((self.data / pins.OVERRIDE_NAME).exists())

    def test_offline_source_gives_clear_error_and_one_log_line(self):
        api = FakeApi(offline=True)
        self.check(api)
        self.assertEqual(self.log.call_count, 1)
        self.assertLessEqual(len(api.calls), 2)  # nach dem ersten Fehler je Quelle nicht weiter probieren
        row = self.row("geyser-spigot")
        self.assertEqual((row["status"], row["status_text"]), ("error", "Quelle nicht erreichbar"))
        self.assertEqual(self.row("packetevents")["status_text"], "Quelle nicht erreichbar")

    def test_missing_hash_in_source_means_no_latest(self):
        self.check(FakeApi(nohash=True))
        row = self.row("geyser-spigot")
        self.assertEqual(row["status"], "error")
        self.assertIn("unbrauchbar", row["status_text"])
        self.assertEqual(row["latest"], "–")
        with self.assertRaises(ValueError):
            pins.update_to_latest(self.data, "geyser-spigot")

    def test_intervals(self):
        day, week = 86400, 7 * 86400
        fresh = {"checked_at": NOW, "plugins": {}}
        off = dict(pins.DEFAULT_SETTINGS, check_interval="off")
        daily = dict(pins.DEFAULT_SETTINGS, check_interval="daily")
        weekly = dict(pins.DEFAULT_SETTINGS, check_interval="weekly")
        self.assertFalse(pins.check_due(off, {"checked_at": 0, "plugins": {}}, NOW))
        self.assertTrue(pins.check_due(daily, {"checked_at": 0, "plugins": {}}, NOW))
        self.assertFalse(pins.check_due(daily, fresh, NOW + day - 60))
        self.assertTrue(pins.check_due(daily, fresh, NOW + day))
        self.assertFalse(pins.check_due(weekly, fresh, NOW + 2 * day))
        self.assertTrue(pins.check_due(weekly, fresh, NOW + week))
        failed = {"checked_at": NOW, "plugins": {"geyser-spigot": {"ok": False}}}
        self.assertFalse(pins.check_due(weekly, failed, NOW + 600))
        self.assertFalse(pins.check_due(weekly, failed, NOW + 3600))
        self.assertTrue(pins.check_due(weekly, failed, NOW + week))

    def test_maybe_check_follows_settings(self):
        api = FakeApi()
        pins.save_settings(self.data, {"check_interval": "off"})
        self.assertIsNone(pins.maybe_check(self.data, api, NOW))
        self.assertEqual(api.calls, [])
        pins.save_settings(self.data, {"check_interval": "daily"})
        self.assertIsNotNone(pins.maybe_check(self.data, api, NOW))
        calls = len(api.calls)
        self.assertIsNone(pins.maybe_check(self.data, api, NOW + 3600))
        self.assertEqual(len(api.calls), calls)
        self.assertIsNotNone(pins.maybe_check(self.data, api, NOW + 86400))

    def test_background_check_only_when_due(self):
        pins.save_settings(self.data, {"check_interval": "off"})
        self.assertFalse(pins.maybe_start_background_check(self.data))


class StatusTests(Base):
    def test_own_build_of_same_version_can_be_reset(self):
        self.write_override({"geyser-spigot": geyser_entry(version="2.12.1", build="1400")})
        self.assertTrue(self.row("geyser-spigot")["chosen"])
        self.assertEqual(self.row("geyser-spigot")["status"], "differs")

    def test_replaced_jar_does_not_reuse_stale_installed_version(self):
        self.write_override({"geyser-spigot": geyser_entry()})
        pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: jar_bytes("Geyser-Spigot", "2.12.0"))
        jar = self.data / "plugins/Geyser-Spigot.jar"
        with zipfile.ZipFile(jar, "w") as archive:
            archive.writestr("plugin.yml", "name: Geyser-Spigot\nversion: 2.11.0\n")
        self.assertEqual(self.row("geyser-spigot")["installed"], "2.11.0")

    def test_reset_keeps_actual_installed_choice_until_restart(self):
        self.write_override({"geyser-spigot": geyser_entry()})
        pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: jar_bytes("Geyser-Spigot", "2.12.0"))
        pins.reset_override(self.data, "geyser-spigot")
        self.assertEqual(self.row("geyser-spigot")["installed"], "2.12.0 (von dir gewählt)")
        self.assertEqual(self.row("geyser-spigot")["status"], "differs")

    def test_unchecked(self):
        self.assertEqual(self.row("geyser-spigot")["status"], "unchecked")

    def test_current(self):
        self.check(FakeApi(geyser=("2.12.1",)))
        row = self.row("geyser-spigot")
        self.assertEqual((row["status"], row["status_text"], row["update"]), ("ok", "aktuell", False))
        self.assertEqual(row["latest"], "2.12.1")

    def test_update_available(self):
        self.check()
        row = self.row("geyser-spigot")
        self.assertEqual((row["status"], row["status_text"], row["update"], row["latest"]), ("update", "Update verfügbar", True, "2.12.2"))
        self.assertEqual(row["builtin"], "2.12.1")
        self.assertEqual(self.row("floodgate")["status"], "ok")

    def test_differs_from_addon_shows_in_normal_row(self):
        self.write_override({"geyser-spigot": geyser_entry()})
        self.check(FakeApi(geyser=("2.12.0", "2.12.1")))
        row = self.row("geyser-spigot")
        self.assertEqual((row["status"], row["status_text"], row["chosen"]), ("differs", "weicht vom Add-on ab", True))
        self.assertEqual(row["label"], "Geyser")
        self.assertEqual([r["label"] for r in pins.status_rows(self.data)], ["Geyser", "Floodgate", "PacketEvents"])

    def test_installed_text_marks_own_choice(self):
        plugins = self.data / "plugins"
        plugins.mkdir()
        (plugins / "Geyser-Spigot.jar").write_bytes(jar_bytes("Geyser-Spigot", "2.12.0"))
        self.write_override({"geyser-spigot": geyser_entry()})
        pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: jar_bytes("Geyser-Spigot", "2.12.0"))
        self.assertEqual(self.row("geyser-spigot")["installed"], "2.12.0 (von dir gewählt)")

    def test_hash_mismatch_installs_nothing_and_shows_error(self):
        plugins = self.data / "plugins"
        plugins.mkdir()
        old = plugins / "Geyser-Spigot-2.11.0.jar"
        old.write_bytes(jar_bytes())
        self.write_override({"geyser-spigot": geyser_entry()})
        result = pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: b"TAMPERED")
        self.assertEqual(result["geyser-spigot"], "failed")
        self.assertEqual(sorted(p.name for p in plugins.iterdir()), ["Geyser-Spigot-2.11.0.jar"])
        self.assertEqual(old.read_bytes(), jar_bytes())
        row = self.row("geyser-spigot")
        self.assertEqual((row["status"], row["status_text"]), ("error", "Prüfwert stimmt nicht, nichts installiert"))
        self.assertEqual(row["installed"], "2.11.0")

    def test_download_failure_shows_error_and_choosing_other_version_clears_it(self):
        self.write_override({"geyser-spigot": geyser_entry()})

        def offline(url):
            raise OSError("unreachable")

        pins.ensure_pins(self.data, bedrock=True, fetch=offline)
        self.assertEqual(self.row("geyser-spigot")["status"], "error")
        pins.reset_override(self.data, "geyser-spigot")
        self.assertEqual(self.row("geyser-spigot")["status"], "unchecked")  # Fehler gehoerte zur alten Wahl

    def test_missing_hash_installs_nothing(self):
        self.write_override({"geyser-spigot": dict(geyser_entry(), hash="")})
        fetched = []
        pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: fetched.append(url) or jar_bytes("Geyser-Spigot", "2.12.0"))
        self.assertTrue(all("/versions/2.12.1/" in url for url in fetched if "/geyser/" in url))  # nur der eingebaute Pin
        self.assertFalse((self.data / "plugins" / "Geyser-Spigot.jar").exists() and
                         (self.data / "plugins" / "Geyser-Spigot.jar").read_bytes() == jar_bytes("Geyser-Spigot", "2.12.0"))


class EnsureWithOverrideTests(Base):
    def test_failed_backup_prevents_replacement(self):
        plugins = self.data / "plugins"
        plugins.mkdir()
        jar = plugins / "Geyser-Spigot.jar"
        jar.write_bytes(jar_bytes())
        self.write_override({"geyser-spigot": geyser_entry()})
        with patch.object(pins.shutil, "copy2", side_effect=OSError("disk full")):
            result = pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: jar_bytes("Geyser-Spigot", "2.12.0"))
        self.assertEqual(result["geyser-spigot"], "failed")
        self.assertEqual(jar.read_bytes(), jar_bytes())
        self.assertIn("Backup", self.row("geyser-spigot")["status_text"])

    def test_override_is_installed_with_its_hash(self):
        self.write_override({"geyser-spigot": geyser_entry()})
        urls = []

        def fetch(url):
            urls.append(url)
            return jar_bytes("Geyser-Spigot", "2.12.0")

        result = pins.ensure_pins(self.data, bedrock=True, fetch=fetch)
        self.assertEqual(result["geyser-spigot"], "installed")
        self.assertIn(geyser_entry()["url"], urls)
        self.assertEqual((self.data / "plugins" / "Geyser-Spigot.jar").read_bytes(), jar_bytes("Geyser-Spigot", "2.12.0"))
        state = json.loads((self.data / pins.STATE_NAME).read_text())
        self.assertEqual((state["geyser-spigot"]["version"], state["geyser-spigot"]["source"]), ("2.12.0", "override"))

    def test_backup_of_old_jar_before_update_follows_setting(self):
        plugins = self.data / "plugins"
        plugins.mkdir()
        (plugins / "Geyser-Spigot-2.11.0.jar").write_bytes(jar_bytes())
        self.write_override({"geyser-spigot": geyser_entry()})
        pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: jar_bytes("Geyser-Spigot", "2.12.0"))
        backups = list((self.data / pins.BACKUP_DIR_NAME).glob("geyser-spigot-*"))
        self.assertEqual([p.read_bytes() for p in backups], [jar_bytes()])

    def test_no_backup_when_setting_off_or_first_install(self):
        plugins = self.data / "plugins"
        plugins.mkdir()
        (plugins / "Geyser-Spigot-2.11.0.jar").write_bytes(jar_bytes())
        pins.save_settings(self.data, {"backup_before_update": False})
        self.write_override({"geyser-spigot": geyser_entry()})
        pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: jar_bytes("Geyser-Spigot", "2.12.0"))
        self.assertFalse((self.data / pins.BACKUP_DIR_NAME).exists())

    def test_invalid_override_logged_and_builtin_used(self):
        self.write_override({"geyser-spigot": dict(geyser_entry(), hash="")})
        urls = []
        pins.ensure_pins(self.data, bedrock=True, fetch=lambda url: urls.append(url) or b"X")
        self.assertIn(pins.builtin_entry("geyser-spigot")["url"], urls)
        self.assertTrue(any("ungültiger Override" in str(c.args[0]) for c in self.log.call_args_list))


class ChoiceTests(Base):
    def test_choose_version_from_cached_list_fetches_hash_from_source(self):
        api = FakeApi()
        self.check(api)
        entry = pins.choose_version(self.data, "geyser-spigot", "2.12.0", api)
        self.assertEqual(entry["hash"], FakeApi.sha("geyser", "2.12.0"))
        self.assertEqual(entry["build"], "7")
        self.assertEqual(pins.load_override(self.data)["geyser-spigot"]["version"], "2.12.0")
        self.assertTrue(self.row("geyser-spigot")["chosen"])

    def test_choose_version_outside_cached_list_rejected(self):
        api = FakeApi()
        self.check(api)
        for version in ("2.5.0", "9.9.9", "2.12.1/../x", ""):
            with self.subTest(version=version), self.assertRaises(ValueError):
                pins.choose_version(self.data, "geyser-spigot", version, api)
        self.assertFalse((self.data / pins.OVERRIDE_NAME).exists())

    def test_choose_without_hash_in_source_rejected(self):
        self.check()
        with self.assertRaises(ValueError):
            pins.choose_version(self.data, "geyser-spigot", "2.12.0", FakeApi(nohash=True))
        self.assertFalse((self.data / pins.OVERRIDE_NAME).exists())

    def test_choose_modrinth_version_uses_cached_entry(self):
        self.check(FakeApi(packetevents=("2.14.0", "2.14.1")))
        entry = pins.choose_version(self.data, "packetevents", "2.14.1")
        self.assertEqual(entry["build"], "modrinth:pe2141")
        self.assertEqual(entry["hash_algorithm"], "sha512")

    def test_update_to_latest_and_reset(self):
        self.check()
        entry = pins.update_to_latest(self.data, "geyser-spigot")
        self.assertEqual(entry["version"], "2.12.2")
        self.assertFalse(self.row("geyser-spigot")["update"])
        pins.reset_override(self.data, "geyser-spigot")
        self.assertTrue(self.row("geyser-spigot")["update"])
        self.assertFalse(self.row("geyser-spigot")["chosen"])


class AutoUpdateTests(Base):
    def test_latest_minor_does_not_hide_available_patch(self):
        api = FakeApi(geyser=("2.12.1", "2.12.2", "2.13.0"))
        pins.save_settings(self.data, {"auto_update": "patch"})
        pins.preflight(self.data, bedrock=True, fetch_json=api)
        self.assertEqual(pins.load_override(self.data)["geyser-spigot"]["version"], "2.12.2")

    def test_off_never_updates(self):
        self.check()
        self.assertEqual(pins.apply_auto_update(self.data, BEDROCK), [])
        self.assertEqual(pins.load_override(self.data), {})

    def test_patch_update_only(self):
        pins.save_settings(self.data, {"auto_update": "patch"})
        self.check(FakeApi(geyser=("2.12.1", "2.12.2"), floodgate=("2.2.5", "2.3.0")))
        updated = pins.apply_auto_update(self.data, BEDROCK)
        self.assertEqual(updated, ["Geyser 2.12.1 -> 2.12.2"])
        override = pins.load_override(self.data)
        self.assertEqual(set(override), {"geyser-spigot"})
        self.assertEqual(override["geyser-spigot"]["hash"], FakeApi.sha("geyser", "2.12.2"))

    def test_no_major_or_minor_jump(self):
        pins.save_settings(self.data, {"auto_update": "patch"})
        self.check(FakeApi(geyser=("2.12.1", "2.13.0"), floodgate=("2.2.5", "3.0.0")))
        self.assertEqual(pins.apply_auto_update(self.data, BEDROCK), [])
        self.assertEqual(pins.load_override(self.data), {})

    def test_inactive_plugins_are_skipped(self):
        pins.save_settings(self.data, {"auto_update": "patch"})
        self.check(FakeApi(geyser=("2.12.1",), packetevents=("2.14.0", "2.14.1")))
        self.assertEqual(pins.apply_auto_update(self.data, BEDROCK), [])
        self.assertEqual(pins.apply_auto_update(self.data, {"bedrock": False, "grim": True}), ["PacketEvents 2.14.0 -> 2.14.1"])

    def test_never_without_hash(self):
        pins.save_settings(self.data, {"auto_update": "patch"})
        self.check(FakeApi(geyser=("2.12.1", "2.12.2"), nohash=True))
        self.assertEqual(pins.apply_auto_update(self.data, BEDROCK), [])
        self.assertEqual(pins.load_override(self.data), {})

    def test_preflight_checks_updates_and_never_raises(self):
        pins.save_settings(self.data, {"auto_update": "patch"})
        pins.preflight(self.data, True, False, FakeApi(geyser=("2.12.1", "2.12.2")))
        self.assertEqual(pins.load_override(self.data)["geyser-spigot"]["version"], "2.12.2")
        pins.preflight(self.data / "gibt" / "es" / "nicht", True, False, FakeApi(offline=True))  # wirft nicht


class SettingsTests(Base):
    def test_defaults(self):
        self.assertEqual(pins.load_settings(self.data), {"check_interval": "daily", "auto_update": "off", "backup_before_update": True})

    def test_save_and_reload(self):
        pins.save_settings(self.data, {"check_interval": "weekly", "auto_update": "patch", "backup_before_update": False})
        self.assertEqual(pins.load_settings(self.data), {"check_interval": "weekly", "auto_update": "patch", "backup_before_update": False})

    def test_invalid_values_rejected_and_file_unchanged(self):
        for values in ({"check_interval": "hourly"}, {"auto_update": "all"}, {"backup_before_update": "yes"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                pins.save_settings(self.data, values)
        self.assertFalse((self.data / pins.SETTINGS_NAME).exists())

    def test_broken_settings_file_falls_back_to_defaults(self):
        (self.data / pins.SETTINGS_NAME).write_text('{"check_interval": "x", "auto_update": 3}', encoding="utf-8")
        self.assertEqual(pins.load_settings(self.data), pins.DEFAULT_SETTINGS)


# ---------------------------------------------------------------- Oberflaeche (Handler ohne HTTP)

def load_plugin_browser(data_dir):
    saved = os.environ.get("MINECRAFT_DATA_DIR")
    os.environ["MINECRAFT_DATA_DIR"] = str(data_dir)
    try:
        spec = importlib.util.spec_from_file_location("plugin_browser_pins_ui_under_test", LIB / "plugin_browser.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if saved is None:
            os.environ.pop("MINECRAFT_DATA_DIR", None)
        else:
            os.environ["MINECRAFT_DATA_DIR"] = saved


class UiBase(Base):
    def setUp(self):
        super().setUp()
        self.pb = load_plugin_browser(self.data)
        self.pb.SECURITY_MODULE = LIB / "security.py"
        self.pb.DATA_DIR = self.data
        self.mod = self.pb.load_plugin_pins_module()
        for target in (patch.object(self.mod, "log"), patch.object(self.pb, "start_plugin_pins_check")):
            target.start()
            self.addCleanup(target.stop)
        self.form, self.messages, self.admin = {}, [], True
        self.pb.load_options = lambda: {}
        self.pb.parse_urlencoded_form = lambda handler: dict(self.form)
        self.handler = self.pb.PluginBrowser.__new__(self.pb.PluginBrowser)
        self.handler.is_admin = lambda options: self.admin
        self.handler.render_index = lambda message="", **kwargs: self.messages.append((message, kwargs.get("tab")))

    def act(self, action, **form):
        self.form = form
        self.messages.clear()
        self.handler.plugin_pins_action(action)
        self.assertEqual(len(self.messages), 1)
        return self.messages[0]

    def data_files(self):
        return sorted(p.name for p in self.data.iterdir())


class AdminOnlyTests(UiBase):
    def test_every_write_path_requires_admin(self):
        self.admin = False
        api = FakeApi()
        with patch.object(self.mod, "http_json", api):
            for action, form in (
                ("check", {}),
                ("select", {"plugin": "geyser-spigot", "version": "2.12.0"}),
                ("update", {"plugin": "geyser-spigot"}),
                ("reset", {"plugin": "geyser-spigot"}),
                ("settings", {"check_interval": "off", "auto_update": "patch"}),
            ):
                with self.subTest(action=action):
                    message, tab = self.act(action, **form)
                    self.assertIn("nur im Adminmodus", message)
                    self.assertEqual(tab, "plugins")
        self.assertEqual(api.calls, [])
        self.assertEqual(self.data_files(), [])

    def test_route_is_wired_in_do_post(self):
        self.admin = False
        self.handler.path = "/plugin_pins_action?action=reset"
        self.handler.do_POST()
        self.assertIn("nur im Adminmodus", self.messages[0][0])
        self.assertEqual(self.data_files(), [])

    def test_admin_flow(self):
        api = FakeApi()
        with patch.object(self.mod, "http_json", api):
            message, _ = self.act("check")
            self.assertEqual(message, "Prüfung abgeschlossen.")
            message, _ = self.act("select", plugin="geyser-spigot", version="2.12.0")
            self.assertIn("Geyser 2.12.0 gewählt", message)
            self.assertEqual(self.mod.load_override(self.data)["geyser-spigot"]["version"], "2.12.0")
            message, _ = self.act("update", plugin="geyser-spigot")
            self.assertIn("2.12.2", message)
            message, _ = self.act("reset", plugin="geyser-spigot")
            self.assertIn("Add-on-Stand", message)
            self.assertEqual(self.mod.load_override(self.data), {})
            message, _ = self.act("settings", check_interval="weekly", auto_update="patch", backup_before_update="true")
            self.assertEqual(message, "Einstellungen gespeichert.")
            self.assertEqual(self.mod.load_settings(self.data), {"check_interval": "weekly", "auto_update": "patch", "backup_before_update": True})
            self.act("settings", settings_form="plugin_pins", check_interval="daily", auto_update="off")  # eigenes Formular: Haken fehlt => aus
            self.assertFalse(self.mod.load_settings(self.data)["backup_before_update"])

    def test_admin_errors_are_reported_not_raised(self):
        message, _ = self.act("select", plugin="evil", version="2.12.0")
        self.assertTrue(message.startswith("Plugin-Versionen: Aktion fehlgeschlagen"), message)
        message, _ = self.act("settings", check_interval="hourly", auto_update="off")
        self.assertIn("fehlgeschlagen", message)
        message, _ = self.act("unbekannt")
        self.assertEqual(message, "Unbekannte Aktion.")
        self.assertEqual(self.data_files(), [])

    def test_check_failure_is_reported(self):
        with patch.object(self.mod, "http_json", FakeApi(offline=True)):
            message, _ = self.act("check")
        self.assertIn("Fehler bei: Geyser, Floodgate, PacketEvents", message)


class RenderTests(UiBase):
    def test_dashboard_respects_effective_grim_and_server_type(self):
        self.assertEqual(self.pb.plugin_pins_active({"anticheat_profile": "off"})["grim"], False)
        self.assertEqual(self.pb.plugin_pins_active({"anticheat_profile": "balanced"})["grim"], True)
        self.mod.run_check(self.data, FakeApi(packetevents=("2.14.1",)), NOW)
        self.assertEqual(self.pb.render_plugin_pins_banner({
            "bedrock_enabled": False, "security_enabled": True, "grim_enabled": True,
            "anticheat_profile": "off"}), "")
        self.assertEqual(self.pb.render_plugin_pins_banner({
            "bedrock_enabled": True, "security_enabled": True, "grim_enabled": True,
            "server_type": "VANILLA"}), "")

    def panel(self, admin=True, options=None, restart="<form id='restart'></form>"):
        return self.pb.render_plugin_pins_panel(options or {}, admin, restart)

    def test_table_columns_rows_and_actions(self):
        self.mod.run_check(self.data, FakeApi(packetevents=("2.14.0", "2.14.1")), NOW)
        html_text = self.panel()
        for text in ("Plugin-Versionen (fest gepinnt)", "Eingebaut (Add-on)", "Installiert", "Neueste gefunden", "Status", "Aktion",
                     "Bedrock-Brücke", "Bedrock-Login", "nur bei aktivem Grim", "Update verfügbar", "aktuell",
                     "Aktualisieren", "Version wählen ▾", "Jetzt prüfen", "Letzte Prüfung:", "Hash holt das Add-on selbst"):
            self.assertIn(text, html_text)
        self.assertEqual(html_text.count(">Aktualisieren<"), 2)  # Geyser und PacketEvents
        self.assertNotIn("Zurück auf Add-on-Stand", html_text)
        self.assertNotIn("eigene Wahl", html_text)

    def test_own_choice_stays_in_normal_row_with_reset(self):
        api = FakeApi()
        self.mod.run_check(self.data, api, NOW)
        self.mod.choose_version(self.data, "geyser-spigot", "2.12.0", api)
        html_text = self.panel()
        self.assertIn("weicht vom Add-on ab", html_text)
        self.assertEqual(html_text.count("Zurück auf Add-on-Stand"), 1)
        self.assertEqual(html_text.count("<b>Geyser</b>"), 1)

    def test_errors_in_clear_text(self):
        self.mod.run_check(self.data, FakeApi(offline=True), NOW)
        self.assertIn("Quelle nicht erreichbar", self.panel())

    def test_settings_block_and_restart_hint(self):
        html_text = self.panel()
        for text in ("Einstellungen", "Nach neuen Versionen suchen", "täglich", "wöchentlich", "Updates automatisch installieren",
                     "nur Patch-Versionen", "Vor jedem Update ein Backup anlegen", "Änderung wird erst beim nächsten Serverstart wirksam",
                     "id='restart'"):
            self.assertIn(text, html_text)
        self.assertIn("<option value='daily' selected>", html_text)
        self.assertIn("<option value='off' selected>aus</option>", html_text)
        self.assertIn(" checked", html_text)
        self.assertNotIn("id='restart'", self.panel(restart=""))
        self.assertIn("Änderung wird erst beim nächsten Serverstart wirksam", self.panel(restart=""))

    def test_non_admin_sees_table_but_disabled_controls(self):
        self.mod.run_check(self.data, FakeApi(), NOW)
        html_text = self.panel(admin=False)
        self.assertIn("Update verfügbar", html_text)
        self.assertNotIn("Aktualisieren</button>", html_text.replace("disabled>Aktualisieren</button>", ""))
        self.assertIn("disabled>Jetzt prüfen</button>", html_text)

    def test_dashboard_banner_only_with_updates(self):
        options = {"bedrock_enabled": True, "security_enabled": False}
        self.assertEqual(self.pb.render_plugin_pins_banner(options), "")
        self.mod.run_check(self.data, FakeApi(geyser=("2.12.1",), packetevents=("2.14.0", "2.14.1")), NOW)
        self.assertEqual(self.pb.render_plugin_pins_banner(options), "")  # PacketEvents zaehlt nur bei aktivem Grim
        self.mod.run_check(self.data, FakeApi(), NOW)
        banner = self.pb.render_plugin_pins_banner(options)
        self.assertIn("1 Plugin-Update verfügbar", banner)
        self.assertIn("Geyser 2.12.2", banner)
        self.assertIn("./?tab=plugins", banner)
        self.assertIn("Zu Plugin-Versionen", banner)
        self.mod.run_check(self.data, FakeApi(packetevents=("2.14.0", "2.14.1")), NOW)
        both = self.pb.render_plugin_pins_banner({"bedrock_enabled": True, "security_enabled": True, "grim_enabled": True})
        self.assertIn("2 Plugin-Updates verfügbar", both)
        self.assertIn("PacketEvents 2.14.1", both)


if __name__ == "__main__":
    unittest.main()

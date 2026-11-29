#!/usr/bin/env python3
"""Tests fuer plugin_pins.py: Hashpruefung, Austausch alter JARs, Bedingungen, offline. Kein Netz."""
import hashlib
from plugin_jar_fixtures import jar_bytes
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft"
_spec = importlib.util.spec_from_file_location("plugin_pins", LIB / "plugin_pins.py")
pins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pins)


def make_pins():
    """Test-Tabelle mit eigenen Inhalten und Hashes (gleiche Struktur wie PINS)."""
    contents = {"geyser-spigot": jar_bytes("Geyser-Spigot", "2.12.1"), "floodgate": jar_bytes("floodgate", "2.2.5"), "packetevents": jar_bytes("packetevents", "2.14.0")}
    table = []
    for pin in pins.PINS:
        entry = dict(pin)
        entry["hash"] = hashlib.new(pin["hash_algorithm"], contents[pin["id"]]).hexdigest()
        entry["body"] = contents[pin["id"]]
        table.append(entry)
    return tuple(table), {p["url"]: p["body"] for p in table}


class FakeFetch:
    def __init__(self, bodies, error=None):
        self.bodies, self.error, self.calls = bodies, error, []

    def __call__(self, url):
        self.calls.append(url)
        if self.error:
            raise self.error
        return self.bodies[url]


class PluginPinTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self._tmp.cleanup)
        self.data = Path(self._tmp.name)
        self.plugins = self.data / "plugins"
        self.plugins.mkdir()
        self.table, self.bodies = make_pins()
        log = patch.object(pins, "log")
        self.logs = log.start()
        self.addCleanup(log.stop)

    def run_pins(self, fetch, **kw):
        return pins.ensure_pins(self.data, fetch=fetch, pins=self.table, **kw)

    def logtext(self):
        return "\n".join(str(c.args[0]) for c in self.logs.call_args_list)

    def names(self):
        return sorted(p.name for p in self.plugins.iterdir())

    def test_real_table_is_complete_and_has_no_latest(self):
        for pin in pins.PINS:
            for key in ("id", "version", "build", "url", "filename", "hash_algorithm", "hash", "old_patterns", "condition"):
                self.assertTrue(pin[key], key)
            self.assertNotIn("latest", pin["url"].lower())
            self.assertEqual(len(pin["hash"]), hashlib.new(pin["hash_algorithm"]).digest_size * 2)
            self.assertTrue(pin["url"].startswith("https://"))

    def test_installs_all_when_bedrock_and_grim(self):
        result = self.run_pins(FakeFetch(self.bodies), bedrock=True, grim=True)
        self.assertEqual(set(result.values()), {"installed"})
        self.assertEqual((self.plugins / "Geyser-Spigot.jar").read_bytes(), jar_bytes("Geyser-Spigot", "2.12.1"))
        self.assertEqual((self.plugins / "floodgate-spigot.jar").read_bytes(), jar_bytes("floodgate", "2.2.5"))
        self.assertEqual((self.plugins / "packetevents-spigot-2.14.0.jar").read_bytes(), jar_bytes("packetevents", "2.14.0"))
        self.assertEqual(len(self.names()), 3)  # keine Temp-Dateien

    def test_hash_mismatch_not_installed_and_logged(self):
        bodies = dict(self.bodies)
        bodies[self.table[0]["url"]] = b"TAMPERED"
        result = self.run_pins(FakeFetch(bodies), bedrock=True)
        self.assertEqual(result["geyser-spigot"], "failed")
        self.assertEqual(self.names(), ["floodgate-spigot.jar"])  # kein Geyser, keine Temp-Datei
        text = self.logtext()
        self.assertIn("Geyser-Spigot 2.12.1", text)
        self.assertIn(self.table[0]["hash"], text)
        self.assertIn(hashlib.sha256(b"TAMPERED").hexdigest(), text)
        self.assertEqual(result["floodgate"], "installed")

    def test_hash_mismatch_keeps_old_jar(self):
        old = self.plugins / "Geyser-Spigot-2.11.0.jar"
        old.write_bytes(jar_bytes())
        bodies = dict(self.bodies)
        bodies[self.table[0]["url"]] = b"TAMPERED"
        self.run_pins(FakeFetch(bodies), bedrock=True)
        self.assertTrue(old.exists())

    def test_old_jars_replaced_after_verification(self):
        (self.plugins / "Geyser-Spigot-2.11.0.jar").write_bytes(jar_bytes())
        (self.plugins / "Geyser-Spigot.jar").write_bytes(jar_bytes("Geyser-Spigot", "2.10.0"))
        (self.plugins / "floodgate-2.2.4.jar").write_bytes(jar_bytes("floodgate", "2.2.4"))
        (self.plugins / "packetevents-spigot-2.9.5.jar").write_bytes(jar_bytes("packetevents", "2.9.5"))
        (self.plugins / "GrimAC.jar").write_bytes(b"GRIM")
        (self.plugins / "Geyser-Extras.jar").write_bytes(b"OTHER")
        self.run_pins(FakeFetch(self.bodies), bedrock=True, grim=True)
        self.assertEqual(self.names(), ["Geyser-Extras.jar", "Geyser-Spigot.jar", "GrimAC.jar",
                                        "floodgate-spigot.jar", "packetevents-spigot-2.14.0.jar"])
        self.assertEqual((self.plugins / "Geyser-Spigot.jar").read_bytes(), jar_bytes("Geyser-Spigot", "2.12.1"))

    def test_existing_correct_file_no_download(self):
        (self.plugins / "Geyser-Spigot.jar").write_bytes(jar_bytes("Geyser-Spigot", "2.12.1"))
        (self.plugins / "floodgate-spigot.jar").write_bytes(jar_bytes("floodgate", "2.2.5"))
        fetch = FakeFetch(self.bodies)
        result = self.run_pins(fetch, bedrock=True)
        self.assertEqual(fetch.calls, [])
        self.assertEqual(set(result.values()), {"present"})

    def test_correct_file_under_other_name_kept_stale_removed(self):
        (self.plugins / "Geyser-Spigot-2.12.1.jar").write_bytes(jar_bytes("Geyser-Spigot", "2.12.1"))
        (self.plugins / "Geyser-Spigot-2.11.0.jar").write_bytes(jar_bytes())
        fetch = FakeFetch(self.bodies)
        self.run_pins(fetch, bedrock=True)
        self.assertEqual([c for c in fetch.calls if "/geyser/" in c], [])
        self.assertEqual([p.name for p in self.plugins.glob("Geyser*")], ["Geyser-Spigot-2.12.1.jar"])

    def test_grim_off_no_packetevents(self):
        fetch = FakeFetch(self.bodies)
        result = self.run_pins(fetch, bedrock=True, grim=False)
        self.assertNotIn("packetevents", result)
        self.assertEqual(list(self.plugins.glob("packetevents*")), [])
        self.assertFalse(any("packetevents" in c for c in fetch.calls))

    def test_bedrock_off_no_geyser_floodgate(self):
        fetch = FakeFetch(self.bodies)
        result = self.run_pins(fetch, bedrock=False, grim=True)
        self.assertEqual(set(result), {"packetevents"})
        self.assertEqual(self.names(), ["packetevents-spigot-2.14.0.jar"])
        self.assertFalse(any("geysermc" in c for c in fetch.calls))

    def test_nothing_active_no_calls(self):
        fetch = FakeFetch(self.bodies)
        self.assertEqual(self.run_pins(fetch), {})
        self.assertEqual(fetch.calls, [])

    def test_offline_no_exception_keeps_existing(self):
        old = self.plugins / "Geyser-Spigot-2.11.0.jar"
        old.write_bytes(jar_bytes())
        fetch = FakeFetch(self.bodies, error=OSError("Network is unreachable"))
        result = self.run_pins(fetch, bedrock=True, grim=True)
        self.assertEqual(set(result.values()), {"failed"})
        self.assertTrue(old.exists())
        self.assertIn("fehlgeschlagen", self.logtext())

    def test_http_error_no_exception(self):
        err = urllib.error.HTTPError("https://example.invalid", 503, "unavailable", {}, io.BytesIO(b""))
        result = self.run_pins(FakeFetch(self.bodies, error=err), bedrock=True)
        self.assertEqual(set(result.values()), {"failed"})

    def test_latest_26_3_is_independent_of_minecraft_version(self):
        # ensure_pins kennt keine Minecraft-Version: LATEST/26.3 fuehrt nie zum Ueberspringen.
        import inspect
        self.assertNotIn("version", inspect.signature(pins.ensure_pins).parameters)
        result = self.run_pins(FakeFetch(self.bodies), bedrock=True, grim=True)
        self.assertEqual(set(result.values()), {"installed"})

    def test_bedrock_prepare_does_not_resolve_latest(self):
        spec = importlib.util.spec_from_file_location("bedrock_pin_test", LIB / "bedrock.py")
        bedrock = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bedrock)
        with patch.object(bedrock.plugin_service, "resolve_modrinth", side_effect=AssertionError("latest forbidden")), \
             patch.object(bedrock.plugin_service, "remote_bytes", side_effect=AssertionError("network forbidden")):
            result = bedrock.prepare(self.data, 19132, "LATEST", controlled_start=False)
        self.assertEqual(result["geyser"], "pending")


class GrimResolutionTests(unittest.TestCase):
    """PacketEvents nur bei effektiv aktivem Grim (effective_anticheat_config), sonst Rueckfall."""

    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        for target in (patch.object(pins, "log"),):
            target.start()
            self.addCleanup(target.stop)

    def options(self, data, raw=None):
        path = self.dir / "options.json"
        path.write_text(raw if raw is not None else json.dumps(data), encoding="utf-8")
        return path

    def test_effective_active_installs(self):
        path = self.options({"security_enabled": True, "grim_enabled": True, "anticheat_profile": "balanced"})
        self.assertTrue(pins.resolve_grim(path, False))  # Rueckfall waere aus: Policy entscheidet

    def test_option_on_but_effective_off_not_installed(self):
        path = self.options({"security_enabled": True, "grim_enabled": True, "anticheat_profile": "off"})
        self.assertFalse(pins.resolve_grim(path, True))  # Rueckfall waere an: Policy entscheidet

    def test_grim_option_off(self):
        path = self.options({"security_enabled": True, "grim_enabled": False, "anticheat_profile": "balanced"})
        self.assertFalse(pins.resolve_grim(path, True))

    def test_unreadable_config_falls_back(self):
        for raw in ("{kaputt", "[]", "{}"):
            path = self.options(None, raw=raw)
            self.assertTrue(pins.resolve_grim(path, True), raw)
            self.assertFalse(pins.resolve_grim(path, False), raw)
        self.assertTrue(pins.resolve_grim(self.dir / "fehlt.json", True))
        self.assertFalse(pins.resolve_grim(self.dir / "fehlt.json", False))

    def test_invalid_profile_falls_back(self):
        path = self.options({"security_enabled": True, "grim_enabled": True, "anticheat_profile": "gibtsnicht"})
        self.assertTrue(pins.resolve_grim(path, True))
        self.assertFalse(pins.resolve_grim(path, False))

    def test_cli_uses_effective_grim(self):
        path = self.options({"security_enabled": True, "grim_enabled": True, "anticheat_profile": "off"})
        argv = ["plugin_pins.py", "ensure", "--data-dir", str(self.dir), "--bedrock", "TRUE", "--grim", "TRUE", "--options-file", str(path)]
        with patch.object(sys, "argv", argv), patch.object(pins, "preflight"), patch.object(pins, "ensure_pins") as ensure:
            pins.main()
        self.assertEqual(ensure.call_args.kwargs, {"bedrock": True, "grim": False})

    def test_cli_without_options_file_uses_flag(self):
        argv = ["plugin_pins.py", "ensure", "--data-dir", str(self.dir), "--grim", "TRUE"]
        with patch.object(sys, "argv", argv), patch.object(pins, "preflight"), patch.object(pins, "ensure_pins") as ensure:
            pins.main()
        self.assertEqual(ensure.call_args.kwargs, {"bedrock": False, "grim": True})


class PresetBedrockConditionTests(unittest.TestCase):
    """prepare_plugin_pins und prepare_bedrock_support haengen an derselben Bedingung (BEDROCK_ENABLED)."""
    SCRIPT = ROOT / "minecraft-java/rootfs/usr/local/bin/ha-minecraft"

    def function_source(self, name):
        source = self.SCRIPT.read_text(encoding="utf-8")
        return re.search(r"^" + name + r"\(\) \{\n.*?^\}", source, re.M | re.S).group(0)

    def run_pins_function(self, bedrock, preset):
        bash = os.environ.get("HA_TEST_BASH") or shutil.which("bash")
        if not bash or subprocess.run([bash, "-c", "true"], capture_output=True).returncode != 0:
            self.skipTest("usable bash not available")
        body = (
            'log() { echo "[$1] $2" >&2; }\n'
            'python3() { echo "ARGS $*"; }\n'
            "LIB_DIR=/lib MC_DATA_DIR=/data OPTIONS_FILE=/opt.json SERVER_TYPE=PURPUR "
            f"SECURITY_ENABLED=TRUE GRIM_ENABLED=TRUE BEDROCK_ENABLED={bedrock} PLUGIN_PRESET={preset}\n"
            + self.function_source("prepare_plugin_pins") + "\nprepare_plugin_pins\n")
        return subprocess.run([bash, "-c", body], capture_output=True, text=True, timeout=30)

    def test_preset_without_bedrock_option_installs_no_bedrock_plugins(self):
        for preset in ("BEDROCK_GEYSER", "FAMILY_STARTER"):
            result = self.run_pins_function("FALSE", preset)
            self.assertIn("--bedrock FALSE", result.stdout, preset)
            self.assertIn("--options-file /opt.json", result.stdout)

    def test_bedrock_option_installs(self):
        result = self.run_pins_function("TRUE", "MANUAL")
        self.assertIn("--bedrock TRUE", result.stdout)

    def test_prepare_bedrock_support_uses_same_condition(self):
        function = self.function_source("prepare_bedrock_support")
        self.assertIn('[[ "${BEDROCK_ENABLED}" == "TRUE" ]]', function)
        self.assertNotIn("PLUGIN_PRESET", function)


if __name__ == "__main__":
    unittest.main()

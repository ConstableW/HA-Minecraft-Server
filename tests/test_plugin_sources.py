#!/usr/bin/env python3
"""Offline regressions for the source responses observed on 2026-11-29."""
import copy
import json
import socket
import ssl
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import test_plugin_pins_ui as ui

pins = ui.pins


class SourceTests(unittest.TestCase):
    def setUp(self):
        scratch = ui.ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.data = Path(tempfile.mkdtemp(prefix="plugin-sources-", dir=scratch))
        self.api = ui.FakeApi()
        for target in (patch.object(pins, "log"),
                       patch.object(pins, "open_source", side_effect=AssertionError("network forbidden"))):
            target.start()
            self.addCleanup(target.stop)

    def test_real_geyser_and_floodgate_response_shapes(self):
        for pid, project, version, build in (("geyser-spigot", "geyser", "2.12.1", 1314),
                                             ("floodgate", "floodgate", "2.2.5", 141)):
            base = f"https://download.geysermc.org/v2/projects/{project}"
            # Relevant fields captured from HTTP 200 responses; no network in tests.
            responses = {
                base: {"project_id": project, "project_name": project.title(), "versions": [version]},
                f"{base}/versions/{version}/builds": {
                    "project_id": project, "version": version, "builds": [
                        {"build": build, "channel": "default", "promoted": False,
                         "downloads": {"spigot": {"name": pins.META[pid]["filename"], "sha256": "a" * 64}}},
                        {"build": build - 1, "downloads": {"spigot": {"sha256": "b" * 64}}},
                    ]},
            }
            with self.subTest(project=project):
                result = pins.check_source(pid, responses.__getitem__)
                self.assertEqual(result["latest"]["version"], version)
                self.assertEqual(result["latest"]["build"], str(build))
                self.assertEqual(result["latest"]["hash"], "a" * 64)

    def test_geyser_schema_and_project_errors_are_not_network_errors(self):
        for response in ({"project_id": "wrong", "versions": ["2.12.1"]},
                         {"project_id": "geyser", "versions": "2.12.1"}, [], None):
            with self.subTest(response=response):
                result = pins.run_check(self.data, lambda url: response)
                self.assertEqual(result["plugins"]["geyser-spigot"]["error"], pins.ERR_UNUSABLE)

    def test_dns_timeout_http_tls_and_json_errors(self):
        cases = [
            (urllib.error.URLError(socket.gaierror(-2, "name unavailable")), pins.ERR_DNS),
            (TimeoutError("timed out"), pins.ERR_TIMEOUT),
            (urllib.error.URLError(TimeoutError("timed out")), pins.ERR_TIMEOUT),
            (urllib.error.URLError(ssl.SSLCertVerificationError("certificate")), pins.ERR_TLS),
            (urllib.error.URLError(ConnectionRefusedError()), pins.ERR_UNREACHABLE),
            (json.JSONDecodeError("bad", "{", 1), pins.ERR_PARSE),
        ] + [(urllib.error.HTTPError("https://download.geysermc.org/v2/projects/geyser", code, "error", {}, None),
              f"Quelle: HTTP {code}") for code in (404, 500)]
        for exc, text in cases:
            with self.subTest(error=text), patch.object(pins, "log") as log:
                def fail(url):
                    raise exc
                result = pins.run_check(self.data, fail)
                self.assertTrue(all(record["error"] == text for record in result["plugins"].values()))
                rows = pins.status_rows(self.data)
                self.assertTrue(all(row["status_text"] == text and row["latest"] == "–" for row in rows))
                log.assert_called_once()
                self.assertNotIn("\n", log.call_args.args[0])

    def test_http_error_does_not_poison_sibling_project(self):
        def fetch(url):
            if url == ui.GEY + "geyser":
                raise urllib.error.HTTPError(url, 404, "missing", {}, None)
            return self.api(url)
        result = pins.run_check(self.data, fetch)
        self.assertEqual(result["plugins"]["geyser-spigot"]["error"], "Quelle: HTTP 404")
        self.assertTrue(result["plugins"]["floodgate"]["ok"])

    def test_json_parser_headers_timeout_and_errors(self):
        for body, expected in ((b"{", pins.ERR_PARSE), (b"\xff", pins.ERR_PARSE)):
            with self.subTest(body=body):
                response = MagicMock()
                response.__enter__.return_value.read.return_value = body
                with patch.object(pins, "open_source", return_value=response) as opener:
                    result = pins.run_check(self.data)
                self.assertEqual(result["plugins"]["geyser-spigot"]["error"], expected)
                req, timeout = opener.call_args.args
                self.assertEqual(req.get_header("User-agent"), "HA-Minecraft")
                self.assertEqual(req.get_header("Accept"), "application/json")
                self.assertEqual(timeout, 10)

    def releases(self, *versions):
        return ui.FakeApi(packetevents=versions)("https://api.modrinth.com/v2/project/HYKaKraK/version?test")

    def test_packetevents_mixed_versions_are_sorted_semantically(self):
        releases = self.releases("2.9.9", "2.14.0", "2.10.1", "2.15.0")
        prereleases = self.releases("3.0.0", "4.0.0", "5.0.0", "6.0.0", "7.0.0", "8.0.0")
        prereleases[0]["version_type"] = "beta"
        prereleases[1]["version_number"] = "4.0.0-beta.1+spigot"
        prereleases[2]["version_number"] = "5.0.0-SNAPSHOT+spigot"
        prereleases[3]["version_number"] = "6.0.0+velocity"
        prereleases[4]["loaders"] = ["fabric"]
        prereleases[5]["version_number"] = "8.0.0-rc.1+spigot"
        result = pins.check_source("packetevents", lambda url: prereleases + releases)
        self.assertEqual(result["versions"], ["2.15.0", "2.14.0", "2.10.1", "2.9.9"])
        self.assertEqual(result["latest"]["version"], "2.15.0")
        self.assertGreaterEqual(pins.version_tuple(result["latest"]["version"]),
                                pins.version_tuple(pins.builtin_entry("packetevents")["version"]))

    def test_real_packetevents_platform_suffix_and_hash(self):
        builtin = pins.builtin_entry("packetevents")
        release = {"id": "m78nFxYg", "version_number": "2.14.0+spigot", "version_type": "release",
                   "loaders": ["bukkit", "folia", "paper", "purpur", "spigot"],
                   "files": [{"filename": builtin["filename"], "url": builtin["url"], "primary": True,
                              "hashes": {"sha512": builtin["hash"]}}]}
        result = pins.check_source("packetevents", lambda url: self.releases("2.10.1") + [release])
        self.assertEqual(result["latest"], builtin)

    def test_plain_and_v_prefixed_versions_still_work(self):
        for number in ("2.14.0", "v2.14.0", "v2.14.0+spigot"):
            release = self.releases("2.14.0")[0]
            release["version_number"] = number
            with self.subTest(number=number):
                self.assertEqual(pins.check_source("packetevents", lambda url: [release])["latest"]["version"], "2.14.0")

    def test_wrong_artifact_or_hash_is_never_selected(self):
        good = self.releases("2.14.0")[0]
        newer = self.releases("2.15.0")[0]
        for change in ({"filename": "packetevents-velocity-2.15.0.jar"},
                       {"filename": "packetevents-spigot-2.15.0-sources.jar"},
                       {"hashes": []}, {"hashes": {"sha512": "bad"}},
                       {"url": "https://evil.example/packetevents-spigot-2.15.0.jar"}):
            candidate = copy.deepcopy(newer)
            candidate["files"][0].update(change)
            with self.subTest(change=change):
                result = pins.check_source("packetevents", lambda url: [candidate, good])
                self.assertEqual(result["latest"]["version"], "2.14.0")

    def test_source_older_than_pin_is_error_not_fake_latest(self):
        def fetch(url):
            return self.releases("2.10.1") if "api.modrinth.com" in url else self.api(url)
        result = pins.run_check(self.data, fetch)
        record = result["plugins"]["packetevents"]
        self.assertFalse(record["ok"])
        self.assertEqual(record["error"], pins.ERR_OLDER)
        self.assertIsNone(record["latest"])
        with self.assertRaises(ValueError):
            pins.update_to_latest(self.data, "packetevents")

    def test_old_cache_is_rechecked_once(self):
        pins.atomic_write_json(self.data / pins.CHECK_NAME,
                               {"checked_at": ui.NOW, "plugins": {"packetevents": {"latest": {"version": "2.10.1"}}}})
        self.assertEqual(pins.load_check(self.data)["plugins"], {})
        self.assertIsNotNone(pins.maybe_check(self.data, self.api, ui.NOW + 1))
        self.assertIsNone(pins.maybe_check(self.data, self.api, ui.NOW + 2))

    def jar(self, files, name="floodgate-spigot.jar"):
        directory = self.data / "plugins"
        directory.mkdir(exist_ok=True)
        path = directory / name
        with zipfile.ZipFile(path, "w") as archive:
            for key, value in files.items():
                archive.writestr(key, value)
        return path

    def test_floodgate_snapshot_preserves_display_and_compares_numeric_part(self):
        version = "2.2.5-SNAPSHOT (b141-81b65cc)"
        path = self.jar({"plugin.yml": f"name: floodgate\nversion: {version}\n"})
        self.assertEqual(pins.jar_version(path), version)
        self.assertEqual(pins.installed_version_number(version), "2.2.5")
        pins.run_check(self.data, self.api)
        row = next(row for row in pins.status_rows(self.data) if row["id"] == "floodgate")
        self.assertEqual(row["installed"], version)
        self.assertEqual(row["status"], "ok")

    def test_paper_descriptor_precedes_plugin_descriptor(self):
        path = self.jar({"paper-plugin.yml": "version: 2.2.5", "plugin.yml": "version: 2.2.4"})
        self.assertEqual(pins.jar_version(path), "2.2.5")

    def test_invalid_descriptor_falls_back_to_plugin_then_manifest(self):
        for paper in ("version: [", "version: '${version}'", b"\xff", "version: " + "a" * (512 * 1024)):
            with self.subTest(paper=str(paper)[:30]):
                path = self.jar({"paper-plugin.yml": paper, "plugin.yml": "version: 2.2.5"})
                self.assertEqual(pins.jar_version(path), "2.2.5")
        path = self.jar({"plugin.yml": "version: unknown", "META-INF/MANIFEST.MF":
                         "Manifest-Version: 1.0\r\nImplementation-Version: 2.2.5-SNAPSHOT\r\n  (b141-81b65cc)\r\n\r\n"})
        self.assertEqual(pins.jar_version(path), "2.2.5-SNAPSHOT (b141-81b65cc)")

    def test_filename_is_last_fallback(self):
        self.jar({"plugin.yml": "name: floodgate\nversion: unknown"}, "floodgate-spigot-2.2.5.jar")
        self.assertEqual(pins.installed_info(self.data, "floodgate"), ("2.2.5", None))

    def test_invalid_and_non_versioned_jars_remain_unknown(self):
        path = self.jar({"plugin.yml": "version: unknown"})
        self.assertIsNone(pins.jar_version(path))
        path.write_bytes(b"not a zip")
        self.assertIsNone(pins.jar_version(path))


if __name__ == "__main__":
    unittest.main()

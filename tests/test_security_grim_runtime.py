#!/usr/bin/env python3
"""Grim runtime: server version too new for the embedded PacketEvents/cloud (offline)."""
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
sys.path.insert(0, str(LIB))
sys.path.insert(0, str(ROOT / "tests"))
security = importlib.import_module("security")
import test_security_etappe3 as e3  # noqa: E402

TOO_NEW_TEXT = "Server-Version zu neu für diese Grim-Version"


def line(body, thread="Server thread", level="INFO"):
    return f"[12:00:00] [{thread}/{level}]: {body}\n"


STARTUP = ["[GrimAC] Loading server plugin GrimAC v2.3.74-f65930b", "[GrimAC] Enabling GrimAC v2.3.74-f65930b",
           "[GrimAC] Registering tick schedulers"]
TOO_NEW_LOG = (
    line("Loading server plugin GrimAC v2.3.74-f65930b") + line("Enabling GrimAC v2.3.74-f65930b")
    + line("[GrimAC] Failed to start PacketManager", level="ERROR")
    + "java.lang.NullPointerException: Cannot invoke \"Object.toString()\" because "
      "\"SpigotReflectionUtil.NMS_ITEM_STACK_CLASS\" is null\n"
    + line("[GrimAC] Failed to register commands", level="ERROR")
    + "java.lang.ExceptionInInitializerError\n"
    + "Caused by: java.lang.RuntimeException: Couldn't find asBukkitCopy or asCraftMirror method on CraftItemStack\n"
)


class GrimRuntimeTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.paths = security.data_paths(tempfile.mkdtemp(prefix="grimrt-", dir=scratch))
        self.log = self.paths["data"] / "logs/latest.log"
        self.log.parent.mkdir(parents=True)

    def status(self, text):
        self.log.write_text(text, encoding="utf-8")
        return security.parse_grim_runtime_status(self.paths)

    def test_too_new_log_gets_own_state(self):
        status = self.status(TOO_NEW_LOG)
        self.assertIs(status["healthy"], False)
        self.assertIs(status["runtime_compatible"], False)
        self.assertEqual(status["runtime_detection"], "server_too_new")
        self.assertEqual(status["runtime_reason"], "server_version_too_new")
        self.assertEqual(status["runtime_error"], TOO_NEW_TEXT)

    def test_each_marker_alone_with_packet_manager_failure(self):
        for marker in ("NMS_ITEM_STACK_CLASS is null",
                       "Couldn't find asBukkitCopy or asCraftMirror method on CraftItemStack"):
            with self.subTest(marker=marker):
                status = self.status(line("[GrimAC] Failed to start PacketManager", level="ERROR") + marker + "\n")
                self.assertEqual(status["runtime_reason"], "server_version_too_new")

    def test_normal_startup_still_healthy(self):
        status = self.status("".join(line(body) for body in STARTUP))
        self.assertIs(status["healthy"], True)
        self.assertEqual(status["runtime_detection"], "ok")
        self.assertIsNone(status.get("runtime_reason"))

    def test_generic_failure_unchanged(self):
        status = self.status("".join(line(body) for body in STARTUP[:2])
                             + line("[GrimAC] Failed to start PacketManager", level="ERROR"))
        self.assertIs(status["healthy"], False)
        self.assertEqual(status["runtime_error"], "PacketEvents could not start on this server version")
        if "runtime_reason" in status:
            self.assertNotEqual(status["runtime_reason"], "server_version_too_new")
        self.assertNotEqual(status["runtime_detection"], "server_too_new")

    def test_chat_cannot_fake_state(self):
        status = self.status(line("<Mallory> NMS_ITEM_STACK_CLASS is null Failed to start PacketManager"))
        self.assertIsNone(status["healthy"])
        self.assertNotEqual(status["runtime_detection"], "server_too_new")


class GrimRuntimeSanctionTests(unittest.TestCase):
    setUp = e3.SecurityEtappe3Tests.setUp
    fake_rcon = e3.SecurityEtappe3Tests.fake_rcon
    kicks = e3.SecurityEtappe3Tests.kicks
    context = e3.SecurityEtappe3Tests.context
    scenario = e3.SecurityEtappe3Tests.scenario
    feed = e3.SecurityEtappe3Tests.feed
    gate = e3.SecurityEtappe3Tests.gate

    def test_too_new_blocks_kicks(self):
        self.feed(TOO_NEW_LOG.splitlines())
        self.feed(self.scenario())
        self.assertEqual(self.kicks(), [], self.commands_sent)
        decision = self.gate()
        self.assertFalse(decision)
        self.assertEqual(decision["reason"], "grim_not_running")

    def test_running_grim_still_kicks(self):
        self.feed(["[12:00:00] [Server thread/INFO]: " + body for body in STARTUP])
        self.feed(self.scenario())
        self.assertEqual(len(self.kicks()), 1, self.commands_sent)


def modrinth_release(version="2.3.74", game_versions=("26.3",), version_type="release"):
    """Modrinth version object as the versions endpoint returns it (offline fixture)."""
    return {
        "version_number": version,
        "version_type": version_type,
        "game_versions": list(game_versions),
        "files": [{"primary": True, "url": f"https://modrinth.invalid/GrimAC-{version}.jar",
                   "hashes": {"sha512": "0" * 128}}],
    }


class LatestTests(unittest.TestCase):
    def setUp(self):
        # Modrinth answers only through the network layer; the real latest_modrinth_grim_info runs on top of it.
        network = patch.object(security.urllib.request, "urlopen", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)
        modrinth = patch.object(security, "modrinth_grim_versions", return_value=[modrinth_release()])
        modrinth.start()
        self.addCleanup(modrinth.stop)
        download = patch.object(security, "download_file")
        self.download_mock = download.start()
        self.addCleanup(download.stop)
        real_info = security.latest_modrinth_grim_info
        self.latest_seen = []

        def spy(*args, **kwargs):
            info = real_info(*args, **kwargs)
            self.latest_seen.append(info)
            return info

        spy_patch = patch.object(security, "latest_modrinth_grim_info", side_effect=spy)
        spy_patch.start()
        self.addCleanup(spy_patch.stop)

    def paths_with_log(self, log_text):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        paths = security.data_paths(tempfile.mkdtemp(prefix="grimrt-latest-", dir=scratch))
        if log_text is not None:
            (paths["data"] / "logs").mkdir(parents=True)
            (paths["data"] / "logs/latest.log").write_text(log_text, encoding="utf-8")
        return paths

    def test_latest_never_assumes_compatibility(self):
        options = {"server_type": "PAPER", "minecraft_version": "LATEST"}
        for label, log_text in (("empty log", ""), ("missing log", None)):
            with self.subTest(case=label):
                paths = self.paths_with_log(log_text)
                self.assertEqual(security.server_minecraft_version(options, paths), "")
                result = security.prepare_grim(options, paths)
                info = self.latest_seen[-1]
                self.assertIs(info["game_version_matched"], False)
                self.assertEqual(info["game_version"], "")
                self.assertIsNone(result["latest_version"])
                self.assertIsNone(result["download_source"])
                self.assertIn("No compatible Grim build allowed for Minecraft unknown (LATEST)", result["warnings"])
        self.download_mock.assert_not_called()
        self.assertIsNone(security.VERIFIED_GRIM_BUILD)
        build = security.VERIFIED_GRIM_BUILD or {}
        self.assertNotIn("26.3", build.get("minecraft_versions", []))

    def test_modrinth_declaration_is_not_tested_compatibility(self):
        # Modrinth declares 26.3 for the release. That is a declaration, not a test result:
        # it may count as a match, but it yields no pin, no download and no verified state.
        options = {"server_type": "PAPER", "minecraft_version": "26.3"}
        paths = self.paths_with_log(None)
        result = security.prepare_grim(options, paths)
        self.assertIs(self.latest_seen[-1]["game_version_matched"], True)
        self.assertIsNone(security.VERIFIED_GRIM_BUILD)
        self.download_mock.assert_not_called()
        self.assertIs(result["installed"], False)
        self.assertEqual(result["error"], "No verified Grim build pinned; explicit installation required")
        self.assertFalse(list(paths["plugins"].glob("*.jar")))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Offline regressions; scratch files remain for HASEC cleanup."""
import hashlib
import importlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"))
security = importlib.import_module("security")


def line(body, thread="Server thread"):
    return f"[12:00:00] [{thread}/INFO]: {body}\n"


class SecurityEtappe1Tests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.paths = security.data_paths(tempfile.mkdtemp(prefix="etappe1-", dir=scratch))
        self.log = self.paths["data"] / "logs/latest.log"
        self.log.parent.mkdir(parents=True)
        self.options = {"server_type": "PAPER", "minecraft_version": "1.21", "anticheat_profile": "strict",
                        "active_world": "world", "xray_suspicion_enabled": True,
                        "xray_suspicion_rcon_alerts": False, "grim_kick_enabled": True,
                        "grim_kick_threshold": 20}
        network = patch.object(security.urllib.request, "urlopen", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)

    def write_log(self, text):
        self.log.write_text(text, encoding="utf-8")

    def bridge(self):
        return '[HAMinecraftBridge] {"type":"block_break","player":"Alice","block":"diamond_ore","visible":false}'

    def enable_kicks(self):
        # Exercise retained guards/cooldowns behind the future context boundary.
        gate = patch.object(security, "sanction_context_ready", return_value=True)
        gate.start()
        self.addCleanup(gate.stop)
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["enabled"] = True
        config["security_autokick"]["rules"]["Fly"] = security.sanitize_autokick_rule({"autokick": True})
        security.write_autokick_config(self.paths, config)

    def rcon(self, _options, command):
        if command == "list":
            return {"sent": True, "reason": "There are 2 of a max of 10 players online: Alice, .Alice"}
        return {"sent": True, "reason": "ok"}

    def test_h1_bridge_accepts_plugin_rejects_chat(self):
        body = self.bridge()
        forged = [line("<Mallory> " + body), line("[Server] " + body),
                  line(body, "Async Chat Thread - #1"), line("[OtherPlugin] " + body),
                  line("Mallory issued server command: /say " + body), body + "\n"]
        for entry in forged:
            with self.subTest(entry=entry):
                self.write_log(entry)
                self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options), 0)
        self.write_log(line(body))
        self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options), 1)

    def test_h2_bridge_two_polls_one_event_even_after_clear(self):
        self.write_log(line(self.bridge()))
        self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options), 1)
        self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options), 0)
        self.assertEqual(len(security.get_security_events(self.paths)), 1)
        security.clear_security_events(self.paths)
        self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options), 0)

    def test_h2_bridge_limit_does_not_lose_remaining_events(self):
        self.write_log(line(self.bridge()) + line(self.bridge().replace("Alice", "Bob")))
        self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options, max_new=1), 1)
        self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options, max_new=1), 1)
        self.assertEqual(security.collect_xray_bridge_events(self.paths, self.options), 0)

    def startup(self):
        return ["[GrimAC] Loading server plugin GrimAC v2.0", "[GrimAC] Enabling GrimAC v2.0",
                "[GrimAC] Registering tick schedulers"]

    def test_h3_chat_cannot_make_runtime_healthy(self):
        for prefix, thread in (("<Mallory> ", "Server thread"), ("[Server] ", "Server thread"),
                               ("", "Async Chat Thread - #1"), ("[OtherPlugin] ", "Server thread")):
            with self.subTest(prefix=prefix, thread=thread):
                self.write_log("".join(line(prefix + body, thread) for body in self.startup()))
                status = security.parse_grim_runtime_status(self.paths)
                self.assertFalse(status["plugin_discovered"])
                self.assertIsNone(status["healthy"])
                self.assertNotEqual(status["runtime_detection"], "ok")

    def test_h3_unknown_packet_manager_is_not_healthy(self):
        self.write_log("".join(line(body) for body in self.startup()[:2]))
        status = security.parse_grim_runtime_status(self.paths)
        self.assertTrue(status["loaded"])
        self.assertIsNone(status["packet_manager_active"])
        self.assertIsNone(status["healthy"])
        self.assertIsNone(status["runtime_compatible"])
        self.assertEqual(status["runtime_detection"], "unknown")

    def test_h3_real_startup_and_error(self):
        self.write_log("".join(line(body) for body in self.startup()))
        self.assertTrue(security.parse_grim_runtime_status(self.paths)["healthy"])
        with self.log.open("a", encoding="utf-8") as handle:
            handle.write(line("[GrimAC] Failed to start PacketManager"))
        self.assertFalse(security.parse_grim_runtime_status(self.paths)["healthy"])

    def test_h3_update_log_ignores_chat(self):
        for entry in (line("<Mallory> New GrimAC version found! Version 99.0 is available"),
                      line("New GrimAC version found! Version 99.0 is available", "Async Chat Thread - #1")):
            with self.subTest(entry=entry):
                self.assertIsNone(security.parse_grim_update_from_log(entry))

    def jar(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(zipfile.ZipInfo("plugin.yml"), "name: GrimAC\nversion: 2.0\n")
            archive.writestr(zipfile.ZipInfo("padding"), b"x" * security.MIN_GRIM_JAR_BYTES)
        return data.getvalue()

    def release(self, version="2.0", channel="release", games=None, hashes=None):
        return {"version_number": version, "version_type": channel,
                "game_versions": games if games is not None else ["1.21"],
                "files": [{"url": "https://invalid.example/grim.jar", "primary": True,
                           "hashes": hashes if hashes is not None else {"sha512": hashlib.sha512(self.jar()).hexdigest()}}]}

    def prepare(self, versions, data=None, options=None):
        data = self.jar() if data is None else data
        with patch.object(security, "modrinth_grim_versions", return_value=versions), \
                patch.object(security, "download_file", side_effect=lambda _url, path: path.write_bytes(data)) as download:
            result = security.prepare_grim({**(options or self.options), "_grim_install_requested": True, "_controlled_start": True}, self.paths)
        return result, download

    def test_h4_beta_only_never_falls_back_to_incompatible_stable(self):
        versions = [self.release(games=["1.20"]), self.release("2.1-beta", "beta")]
        with patch.object(security, "modrinth_grim_versions", return_value=versions):
            info = security.latest_modrinth_grim_info("1.21")
        self.assertTrue(info["game_version_matched"])
        self.assertIsNone(info["stable"])
        result, download = self.prepare(versions, options={**self.options, "grim_auto_compatible_beta": False})
        download.assert_not_called()
        self.assertFalse(result["installed"])
        self.assertIn("compatible", result["error"])

    def test_h4_compatible_beta_blocked_by_profile_despite_old_option(self):
        result, download = self.prepare([self.release(games=["1.20"]), self.release("2.1-beta", "beta")])
        download.assert_not_called()
        self.assertFalse(result["installed"])

    def test_h4_no_compatible_or_unknown_target_does_not_download(self):
        for target in ("1.99", "LATEST"):
            with self.subTest(target=target):
                result, download = self.prepare([self.release()], options={**self.options, "minecraft_version": target})
                download.assert_not_called()
                self.assertFalse(result["installed"])
                self.assertTrue(result["error"])

    def test_h4_latest_uses_last_trusted_startup_not_old_purpur_or_chat(self):
        self.write_log(line("Loading Purpur old for Minecraft 1.20")
                       + line("Starting minecraft server version 1.21")
                       + line("<Mallory> Starting minecraft server version 9.99"))
        self.assertEqual(security.server_minecraft_version({"minecraft_version": "LATEST"}, self.paths), "1.21")

    def test_h4_catalog_takes_precedence_over_old_update_log(self):
        self.write_log(line("New GrimAC version found! Version 99.0 is available"))
        result, _ = self.prepare([self.release()])
        self.assertEqual(result["latest_available_version"], "2.0")

    def test_h4_status_refresh_preserves_catalog_over_log(self):
        self.write_log(line("New GrimAC version found! Version 99.0 is available"))
        result, _ = self.prepare([self.release()])
        security.write_state(self.paths, {"security": {"grim": result}})
        status = security.get_security_status(self.options, self.paths)
        self.assertEqual(status["grim"]["latest_available_version"], "2.0")

    def test_hash_correct_installs(self):
        data = self.jar()
        result, _ = self.prepare([self.release(hashes={"sha512": hashlib.sha512(data).hexdigest()})], data)
        self.assertIsNone(result["error"])
        self.assertEqual((self.paths["plugins"] / security.GRIM_ACTIVE).read_bytes(), data)
        self.assertFalse((self.paths["plugins"] / security.GRIM_DOWNLOAD).exists())

    def test_hash_wrong_missing_or_malformed_keeps_existing_jar(self):
        self.paths["plugins"].mkdir(parents=True)
        active = self.paths["plugins"] / security.GRIM_ACTIVE
        active.write_bytes(b"previous jar")
        security.write_state(self.paths, {"grim": {"version": "1.0"}})
        for hashes in ({"sha512": "0" * 128}, {}, {"sha512": "invalid"}):
            with self.subTest(hashes=hashes):
                result, _ = self.prepare([self.release(hashes=hashes)])
                self.assertIsNotNone(result["error"])
                self.assertIn("SHA-512", result["error"])
                self.assertEqual(active.read_bytes(), b"previous jar")
                self.assertEqual(result["installed_version"], "1.0")
                self.assertFalse((self.paths["plugins"] / security.GRIM_DOWNLOAD).exists())

    def test_h5_threshold_and_combination_share_context_guards(self):
        self.enable_kicks()
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
            for context in ("lag", "bedrock", "teleport", "bypass"):
                with self.subTest(context=context):
                    direct = security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 20, [context])
                    combined = security.evaluate_combination_autokick(self.paths, self.options, "Alice", "Fly", "high", [context])
                    self.assertFalse(direct["executed"])
                    self.assertFalse(combined["executed"])
                    self.assertEqual(direct["reason"], "false_positive_context")
                    self.assertEqual(combined["reason"], direct["reason"])
        rcon.assert_not_called()

    def test_h5_recorded_context_reaches_both_paths(self):
        self.enable_kicks()
        for context in ("lag", "bedrock", "teleport", "bypass"):
            with self.subTest(context=context), patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
                raw = line(f"[GrimAC] Alice failed Fly (x20) {context}=true")
                parsed = security.parse_grim_violation_line(raw)
                security.record_grim_violation(self.paths, self.options, parsed, raw)
                state = security.read_grim_state(self.paths)
                window = state["combination_windows"]["Alice"]
                self.assertIn(context, window["events"][-1]["false_positive_contexts"])
                result = security.finalize_combination(self.paths, self.options, "Alice", window)
                self.assertFalse(result["decision"]["executed"])
                rcon.assert_not_called()

    def test_h5_bedrock_player_never_kicked(self):
        self.enable_kicks()
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
            result = security.evaluate_grim_threshold_autokick(self.paths, self.options, ".Alice", 100)
            self.assertFalse(result["executed"])
            self.assertEqual(result["reason"], "false_positive_context")
        rcon.assert_not_called()

    def test_h5_both_paths_obey_missing_false_and_global_switch(self):
        self.enable_kicks()
        for enabled in (None, False):
            options = {key: value for key, value in self.options.items() if key != "grim_kick_enabled"}
            if enabled is not None:
                options["grim_kick_enabled"] = enabled
            with self.subTest(enabled=enabled), patch.object(security, "rcon_command") as rcon:
                for result in (security.evaluate_grim_threshold_autokick(self.paths, options, "Alice", 20),
                               security.evaluate_combination_autokick(self.paths, options, "Alice", "Fly", "high", [])):
                    self.assertFalse(result["executed"])
                rcon.assert_not_called()
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["enabled"] = False
        security.write_autokick_config(self.paths, config)
        with patch.object(security, "rcon_command") as rcon:
            for result in (security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 20),
                           security.evaluate_combination_autokick(self.paths, self.options, "Alice", "Fly", "high", [])):
                self.assertEqual(result["reason"], "global_autokick_disabled")
            rcon.assert_not_called()

    def test_h5_threshold_and_combination_share_one_kick_cooldown(self):
        self.enable_kicks()
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
            self.assertFalse(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 19)["executed"])
            self.assertTrue(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 20)["executed"])
            result = security.evaluate_combination_autokick(self.paths, self.options, "Alice", "Fly", "high", [])
            self.assertFalse(result["executed"])
            self.assertIn("cooldown", result["reason"])
        self.assertEqual(sum(call.args[1].startswith("kick ") for call in rcon.call_args_list), 1)
        self.assertFalse(any(call.args[1].startswith("ban") for call in rcon.call_args_list))

    def test_h5_combination_can_kick_when_all_guards_pass(self):
        self.enable_kicks()
        with patch.object(security, "rcon_command", side_effect=self.rcon):
            self.assertTrue(security.evaluate_combination_autokick(self.paths, self.options, "Alice", "Fly", "high", [])["executed"])

    def test_h5_each_attempt_records_exactly_one_decision(self):
        self.enable_kicks()
        with patch.object(security, "rcon_command", side_effect=self.rcon):
            for context in (["lag"], []):
                before = len(security.get_security_events(self.paths))
                result = security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 20, context)
                events = security.get_security_events(self.paths)
                self.assertEqual(len(events), before + 1)
                decisions = [event for event in events if event["details"]["reason"] == result["reason"]]
                self.assertEqual(len(decisions), 1)

    def test_h5_failed_rcon_reserves_shared_cooldown(self):
        self.enable_kicks()
        with patch.object(security, "rcon_command", return_value={"sent": False, "reason": "timeout"}) as rcon:
            first = security.evaluate_combination_autokick(self.paths, self.options, "Alice", "Fly", "high", [])
            second = security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 100)
        self.assertFalse(first["executed"])
        self.assertEqual(second["reason"], "player_cooldown")
        rcon.assert_called_once()

    def test_h5_context_cannot_be_overridden_by_rule(self):
        self.enable_kicks()
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["rules"]["Fly"]["block_on_false_positive_context"] = False
        security.write_autokick_config(self.paths, config)
        with patch.object(security, "rcon_command") as rcon:
            decision = security.evaluate_combination_autokick(self.paths, self.options, "Alice", "Fly", "high", ["bypass"])
            self.assertEqual(decision["reason"], "false_positive_context")
            rcon.assert_not_called()

    def test_xray_observations_and_rules_never_kick(self):
        self.enable_kicks()
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["rules"]["XraySuspicion"] = security.sanitize_autokick_rule({"autokick": True})
        security.write_autokick_config(self.paths, config)
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
            for _ in range(30):
                security.record_xray_observation(self.paths, self.options,
                                                {"player": "Alice", "block": "diamond_ore", "visible": False})
            result = security.evaluate_combination_autokick(self.paths, self.options, "Alice", "XraySuspicion", "high", [])
            self.assertFalse(result["executed"])
            self.assertEqual(result["reason"], "xray_not_sanctionable")
            result = security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 100, check="XraySuspicion")
            self.assertEqual(result["reason"], "xray_not_sanctionable")
            rcon.assert_not_called()


if __name__ == "__main__":
    unittest.main()

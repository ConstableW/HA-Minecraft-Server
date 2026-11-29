#!/usr/bin/env python3
"""Fix E regressions. Scratch data is retained for the HASEC runner to clean up."""
import importlib
import json
import multiprocessing
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
sys.path.insert(0, str(LIB))
options_config = importlib.import_module("options_config")
world_manager = importlib.import_module("world_manager")
security = importlib.import_module("security")


def log_line(player="Alice", vl=20, check="Fly"):
    return f"[12:00:00] [Server thread/INFO]: [GrimAC] {player} failed {check} (x{vl})\n"


def process_status(data_dir, options, start, results):
    """Spawn-compatible worker: real file locks and status processing, fake RCON only."""
    paths = security.data_paths(data_dir)
    def rcon(_options, command):
        if command == "list":
            return {"sent": True, "reason": "There are 1 of a max of 10 players online: Alice"}
        with (paths["data"] / "kicks.txt").open("a", encoding="utf-8") as handle:
            handle.write(command + "\n")
        time.sleep(0.02)
        return {"sent": True, "reason": "ok"}
    security.rcon_command = rcon
    security.sanction_context_ready = lambda *args: True  # Test future context boundary only.
    try:
        start.wait(10)
        security.get_security_status(options, paths)
        # Also contend on the read/modify/write kick cooldown independently of cursor.
        security.evaluate_grim_threshold_autokick(paths, options, "Alice", 20)
        results.put(None)
    except Exception as exc:
        results.put(repr(exc))


from test_security_etappe23 import jar


class SecurityFixETests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.paths = security.data_paths(tempfile.mkdtemp(prefix="fix-e-", dir=scratch))
        self.options = {**options_config.PACKAGED_DEFAULTS, "server_type": "PAPER",
                        "active_world": "world", "level_name": "world",
                        "xray_suspicion_enabled": False, "xray_suspicion_rcon_alerts": False}
        self.log = self.paths["data"] / "logs/latest.log"
        self.log.parent.mkdir(parents=True)
        self.log.write_bytes(b"")
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 0)

    def append_log(self, text):
        with self.log.open("a", encoding="utf-8", newline="") as handle:
            handle.write(text)

    def enable_kicks(self):
        self.options["anticheat_profile"] = "strict"
        gate = patch.object(security, "sanction_context_ready", return_value=True)
        gate.start()
        self.addCleanup(gate.stop)
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["enabled"] = True
        security.write_autokick_config(self.paths, config)
        self.options.update(grim_kick_enabled=True, grim_kick_threshold=20)

    def rcon(self, _options, command):
        if command == "list":
            return {"sent": True, "reason": "There are 2 of a max of 10 players online: Alice, .Alice"}
        time.sleep(0.005)
        return {"sent": True, "reason": "ok"}

    def test_a1_rejects_chat_commands_and_ambiguous_sources(self):
        for body in ("<Mallory> Grim Alice failed Fly (x20)",
                     "<Mallory> [GrimAC] Alice failed Fly (x20)",
                     "Mallory issued server command: /say Grim Alice failed Fly (x20)",
                     "[OtherPlugin] Grim Alice failed Fly (x20)",
                     "[alert] Alice failed Fly VL: 20", "[GrimAC] <Mallory> Alice failed Fly (x20)"):
            with self.subTest(body=body):
                self.assertIsNone(security.parse_grim_violation_line("[12:00:00] [Server thread/INFO]: " + body))
                self.append_log("[12:00:00] [Server thread/INFO]: " + body + "\n")
        self.assertIsNone(security.parse_grim_violation_line("[GrimAC] Alice failed Fly (x20)"))
        with patch.object(security, "execute_autokick") as kick:
            self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 0)
            kick.assert_not_called()

    def test_a1_accepts_only_known_alert_formats(self):
        for line in (log_line(), "[12:00:00 INFO]: Grim » Alice failed Fly (x20)",
                     "[12:00:00 INFO]: Grim Â» Alice failed Fly (x20)",
                     "[12:00:00 INFO]: Grim Alice failed Fly (x20)",
                     "[12:00:00] [Server thread/INFO]: [GrimAC] Alice failed Fly VL: 20 details"):
            with self.subTest(line=line):
                self.assertEqual(security.parse_grim_violation_line(line)["player"], "Alice")

    def test_a2_51_entries_trim_clear_and_reload_never_replay(self):
        self.append_log("".join(log_line(vl=i) for i in range(1, 52)))
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 51)
        security.trim_events(self.paths, 50)
        self.assertEqual(len(security.get_security_events(self.paths)), 50)
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 0)
        security.clear_security_events(self.paths)
        # Reloading paths simulates a fresh caller; all cursor data is on disk.
        self.assertEqual(security.collect_grim_log_events(security.data_paths(self.paths["data"]), self.options), 0)
        self.assertEqual(security.get_security_events(self.paths), [])
        self.append_log(log_line(vl=52))
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 1)

    def test_a2_initial_historical_log_cannot_kick(self):
        other = security.data_paths(self.paths["data"] / "historical")
        path = other["data"] / "logs/latest.log"
        path.parent.mkdir(parents=True)
        path.write_text(log_line(), encoding="utf-8")
        with patch.object(security, "record_grim_violation") as record:
            self.assertEqual(security.collect_grim_log_events(other, self.options), 0)
            record.assert_not_called()

    def test_a2_limits_partial_lines_and_identical_new_lines(self):
        self.append_log(log_line() * 3)
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options, max_new=2), 2)
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 1)
        self.append_log(log_line(vl=21).rstrip("\n"))
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 0)
        self.append_log("\n")
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 1)

    def test_a2_rotation_and_copytruncate_grown_past_old_offset(self):
        self.append_log(log_line())
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 1)
        self.log.replace(self.log.with_name("previous.log"))
        self.log.write_text(log_line(vl=21), encoding="utf-8")
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 1)
        self.log.write_text(log_line(vl=22) + log_line(vl=23), encoding="utf-8")
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 2)
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 0)

    def test_a3_bedrock_name_kept_through_uuid_score_and_kick(self):
        security.atomic_write_json(self.paths["data"] / "usercache.json",
                                   [{"name": "Alice", "uuid": "java-id"}, {"name": ".Alice", "uuid": "bedrock-id"}])
        self.enable_kicks()
        self.append_log(log_line(".Alice", vl=21))
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
            self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 1)
            players = security.read_grim_state(self.paths)["players"]
            self.assertNotIn("java-id", players)
            self.assertEqual(players["bedrock-id"]["player"], ".Alice")
            rcon.assert_not_called()
            decisions = [event for event in security.get_security_events(self.paths)
                         if event.get("check") == "Autokick"]
            self.assertEqual(len(decisions), 1)
            self.assertEqual(decisions[0]["details"]["reason"], "false_positive_context")
            self.append_log(log_line("Alice", vl=21))
            self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 1)
            players = security.read_grim_state(self.paths)["players"]
            self.assertEqual(players["java-id"]["player"], "Alice")
            self.assertEqual(players["bedrock-id"]["player"], ".Alice")
        kicks = [call.args[1] for call in rcon.call_args_list if call.args[1].startswith("kick ")]
        self.assertEqual(len(kicks), 1)
        self.assertTrue(kicks[0].startswith("kick Alice "))

    def test_a4_parallel_status_threads_exactly_one_kick(self):
        self.enable_kicks()
        security.write_state(self.paths, {"security": {}})
        self.append_log(log_line() * 5)
        barrier = threading.Barrier(8)
        def poll(_):
            barrier.wait(timeout=10)
            return security.get_security_status(self.options, self.paths)
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon, ThreadPoolExecutor(8) as pool:
            list(pool.map(poll, range(8)))
        self.assertEqual(sum(call.args[1].startswith("kick ") for call in rcon.call_args_list), 1)
        self.assertEqual(security.read_grim_state(self.paths)["players"]["Alice"]["check_counts"]["Fly"], 5)
        self.assertFalse(list(self.paths["state"].glob("*.tmp")))

    def test_a4_parallel_processes_share_cursor_and_cooldown(self):
        self.enable_kicks()
        security.write_state(self.paths, {"security": {}})
        self.append_log(log_line() * 3)
        ctx = multiprocessing.get_context("spawn")
        start, results = ctx.Event(), ctx.Queue()
        processes = [ctx.Process(target=process_status, args=(str(self.paths["data"]), self.options, start, results)) for _ in range(3)]
        for process in processes:
            process.start()
        start.set()
        for process in processes:
            process.join(20)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual([results.get(timeout=2) for _ in processes], [None] * 3)
        self.assertEqual(len((self.paths["data"] / "kicks.txt").read_text().splitlines()), 1)
        self.assertEqual(security.read_grim_state(self.paths)["players"]["Alice"]["check_counts"]["Fly"], 3)

    def test_a4_separate_ingress_module_instances_share_lock(self):
        self.enable_kicks()
        security.write_state(self.paths, {"security": {}})
        self.append_log(log_line() * 3)
        modules = []
        for _ in range(4):
            spec = importlib.util.spec_from_file_location("security", LIB / "security.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            modules.append(module)
        commands = []
        def rcon(options, command):
            commands.append(command)
            return self.rcon(options, command)
        barrier = threading.Barrier(len(modules))
        def poll(module):
            module.rcon_command = rcon
            module.sanction_context_ready = lambda *args: True
            barrier.wait(timeout=10)
            return module.get_security_status(self.options, self.paths)
        with ThreadPoolExecutor(len(modules)) as pool:
            list(pool.map(poll, modules))
        self.assertEqual(sum(command.startswith("kick ") for command in commands), 1)
        self.assertEqual(security.read_grim_state(self.paths)["players"]["Alice"]["check_counts"]["Fly"], 3)

    def test_a4_legacy_ingress_clear_waits_for_event_transaction(self):
        started = threading.Event()
        finished = threading.Event()
        def clear():
            started.set()
            security.atomic_write_text(self.paths["events"], "")
            finished.set()
        with ThreadPoolExecutor(1) as pool:
            with security.security_lock(self.paths):
                future = pool.submit(clear)
                self.assertTrue(started.wait(2))
                self.assertFalse(finished.wait(0.1))
                security.append_event(self.paths, {"player": "Alice", "check": "Fly"})
            future.result(timeout=5)
        self.assertEqual(security.get_security_events(self.paths), [])
        self.assertEqual(security.collect_grim_log_events(self.paths, self.options), 0)

    def test_a4_atomic_writes_use_distinct_tempfiles(self):
        target = self.paths["state"] / "parallel.json"
        original = os.replace
        sources = []
        def replace(source, destination):
            sources.append(source)
            return original(source, destination)
        with patch.object(security.os, "replace", side_effect=replace), ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: security.atomic_write_json(target, {"value": i}), range(8)))
        self.assertEqual(len(set(sources)), 8)
        self.assertIn(json.loads(target.read_text())["value"], range(8))

    def test_a5_disable_enable_restores_own_jar_offline(self):
        active = self.paths["plugins"] / "GrimAC.jar"
        active.parent.mkdir(parents=True)
        active.write_bytes(jar(version="1.0"))
        security.prepare_grim({**self.options, "grim_enabled": False, "_controlled_start": True}, self.paths)
        self.assertFalse(active.exists())
        with patch.object(security, "latest_modrinth_grim_info", side_effect=OSError("offline")), \
                patch.object(security, "download_file") as download:
            result = security.prepare_grim({**self.options, "_controlled_start": True}, self.paths)
        self.assertTrue(result["enabled_on_disk"])
        self.assertEqual(active.read_bytes(), jar(version="1.0"))
        download.assert_not_called()

    def test_a5_legacy_disabled_directory_requires_explicit_restore(self):
        directory = self.paths["disabled_plugins"]
        directory.mkdir(parents=True)
        (directory / "GrimAC-old.jar").write_bytes(jar(version="1.0"))
        with patch.object(security, "latest_modrinth_grim_info", side_effect=OSError("offline")):
            self.assertFalse(security.prepare_grim(self.options, self.paths)["installed"])
        self.assertTrue(security.plugin_service.restore(self.paths["data"], "grimac", explicit=True))
        security.plugin_service.apply_pending(self.paths["data"], controlled_start=True)
        self.assertEqual((self.paths["plugins"] / "GrimAC.jar").read_bytes(), jar(version="1.0"))

    def prepare_fixture(self):
        self.paths["plugins"].mkdir(parents=True, exist_ok=True)
        (self.paths["plugins"] / "GrimAC.jar").write_bytes(jar(version="1.0"))
        security.write_state(self.paths, {"grim": {"version": "1.0", "installed_version": "1.0"}})
        release = {"version": "2.0", "source": "modrinth", "url": "unused", "channel": "stable", "sha512": security.plugin_service.digest(jar())}
        return {"stable": release, "available": release, "game_version": "1.20", "game_version_matched": True}

    def test_a6_metadata_change_does_not_claim_new_installed_version(self):
        info = self.prepare_fixture()
        with patch.object(security, "latest_modrinth_grim_info", return_value=info), \
                patch.object(security, "configure_grim_datastore_server_name", return_value={"changed": True}), \
                patch.object(security, "download_file") as download:
            result = security.prepare_grim({**self.options, "grim_auto_update": False}, self.paths)
        self.assertEqual(result["installed_version"], "1.0")
        download.assert_not_called()

    def test_a6_only_successful_jar_replacement_changes_version(self):
        info = self.prepare_fixture()
        def download(_url, path):
            path.write_bytes(jar())
        with patch.object(security, "latest_modrinth_grim_info", return_value=info), \
                patch.object(security, "download_file", side_effect=download), \
                patch.object(security, "validate_downloaded_grim"):
            result = security.prepare_grim({**self.options, "_grim_install_requested": True, "_controlled_start": True}, self.paths)
        self.assertEqual(result["installed_version"], "2.0")
        self.assertEqual((self.paths["plugins"] / "GrimAC.jar").read_bytes(), jar())

    def test_a6_failed_download_keeps_version_despite_metadata_change(self):
        info = self.prepare_fixture()
        with patch.object(security, "latest_modrinth_grim_info", return_value=info), \
                patch.object(security, "download_file", side_effect=OSError("offline")), \
                patch.object(security, "configure_grim_datastore_server_name", return_value={"changed": True}):
            result = security.prepare_grim({**self.options, "_grim_install_requested": True, "_controlled_start": True}, self.paths)
        self.assertEqual(result["installed_version"], "1.0")
        self.assertEqual((self.paths["plugins"] / "GrimAC.jar").read_bytes(), jar(version="1.0"))

    def test_a7_unmatched_beta_is_not_installed(self):
        self.prepare_fixture()
        versions = [{"version_number": "2.0-beta", "version_type": "beta", "game_versions": ["1.20"],
                     "files": [{"url": "unused"}]}]
        with patch.object(security, "modrinth_grim_versions", return_value=versions), \
                patch.object(security, "download_file") as download:
            info = security.latest_modrinth_grim_info("1.99")
            self.assertFalse(info["game_version_matched"])
            result = security.prepare_grim({**self.options, "minecraft_version": "1.99"}, self.paths)
        download.assert_not_called()
        self.assertEqual(result["installed_version"], "1.0")
        self.assertIsNone(result["declared_compatible"])

    def test_a7_matched_beta_cannot_be_automatically_installed(self):
        info = self.prepare_fixture()
        info["available"] = {**info["stable"], "version": "2.1-beta", "channel": "beta_or_snapshot"}
        with patch.object(security, "latest_modrinth_grim_info", return_value=info), \
                patch.object(security, "download_file", side_effect=lambda _url, path: path.write_bytes(b"beta")), \
                patch.object(security, "validate_downloaded_grim"):
            self.assertEqual(security.prepare_grim(self.options, self.paths)["installed_version"], "1.0")

    def stats_fixture(self):
        self.options["xray_suspicion_enabled"] = True
        directory = self.paths["data"] / "world/stats"
        directory.mkdir(parents=True)
        path = directory / "Alice.json"
        self.write_stats(path, 0, 0)
        self.assertEqual(security.collect_xray_stats_events(self.paths, self.options), 0)
        return path

    def write_stats(self, path, diamond, gold):
        security.atomic_write_json(path, {"stats": {"minecraft:mined": {
            "minecraft:diamond_ore": diamond, "minecraft:gold_ore": gold}}})

    def test_a9_26_finds_survive_per_block_cap(self):
        path = self.stats_fixture()
        self.write_stats(path, 26, 0)
        self.assertEqual(security.collect_xray_stats_events(self.paths, self.options), 25)
        self.assertEqual(security.collect_xray_stats_events(self.paths, self.options), 1)
        self.assertEqual(security.collect_xray_stats_events(self.paths, self.options), 0)

    def test_a9_max_new_retains_unprocessed_blocks_and_counter_resets(self):
        path = self.stats_fixture()
        self.write_stats(path, 26, 2)
        total = sum(security.collect_xray_stats_events(self.paths, self.options, max_new=3) for _ in range(10))
        self.assertEqual(total, 28)
        self.assertEqual(security.collect_xray_stats_events(self.paths, self.options), 0)
        self.write_stats(path, 0, 0)
        self.assertEqual(security.collect_xray_stats_events(self.paths, self.options), 0)
        self.write_stats(path, 1, 0)
        self.assertEqual(security.collect_xray_stats_events(self.paths, self.options), 1)

    def test_a8_default_off_explicit_toggle_threshold_and_custom_punishments(self):
        self.paths["punishments"].parent.mkdir(parents=True)
        custom = "Punishments:\n  Custom:\n    commands: ['20:0 kick %player% Custom']\n"
        self.paths["punishments"].write_text(custom, encoding="utf-8")
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
            self.assertFalse(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 100)["executed"])
            self.enable_kicks()
            self.options["grim_kick_enabled"] = False
            self.assertFalse(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 100)["executed"])
            self.options["grim_kick_enabled"] = True
            self.assertFalse(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 19)["executed"])
            self.assertTrue(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 20)["executed"])
            self.assertFalse(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 21)["executed"])
        self.assertEqual(sum(call.args[1].startswith("kick ") for call in rcon.call_args_list), 1)
        self.assertEqual(self.paths["punishments"].read_text(encoding="utf-8"), custom)

    def test_a8_threshold_and_combination_share_player_cooldown(self):
        self.enable_kicks()
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["rules"]["Fly"] = security.sanitize_autokick_rule({"autokick": True})
        security.write_autokick_config(self.paths, config)
        with patch.object(security, "rcon_command", side_effect=self.rcon) as rcon:
            self.assertTrue(security.evaluate_grim_threshold_autokick(self.paths, self.options, "Alice", 20)["executed"])
            self.assertFalse(security.evaluate_combination_autokick(self.paths, self.options, "Alice", "Fly", "high", [])["executed"])
        self.assertEqual(sum(call.args[1].startswith("kick ") for call in rcon.call_args_list), 1)


if __name__ == "__main__":
    unittest.main()

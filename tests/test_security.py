#!/usr/bin/env python3
import importlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch

try:
    import yaml
except ImportError:  # pragma: no cover - local Windows Python may not have PyYAML
    yaml = None


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft"


# Import dependencies first so their ImportErrors cannot be swallowed by the
# production modules' optional-import fallbacks.
sys.path.insert(0, str(LIB))
options_config = importlib.import_module("options_config")
world_manager = importlib.import_module("world_manager")
security = importlib.import_module("security")

plugin_browser = importlib.import_module("plugin_browser")


from test_security_etappe23 import jar as plugin_jar


def base_options():
    options = options_config.PACKAGED_DEFAULTS.copy()
    options.update({"server_type": "PAPER", "active_world": "world", "level_name": "world"})
    return options


class SecurityTests(unittest.TestCase):
    def test_sibling_modules_are_loaded_without_fallbacks(self):
        self.assertIs(security.world_manager, world_manager)
        self.assertIs(world_manager.options_config, options_config)

    def test_defaults_include_security_center(self):
        self.assertIs(options_config.PACKAGED_DEFAULTS["security_enabled"], True)
        self.assertIs(options_config.PACKAGED_DEFAULTS["anti_xray_enabled"], True)
        self.assertEqual(options_config.PACKAGED_DEFAULTS["anti_xray_engine_mode"], 2)
        self.assertIs(options_config.PACKAGED_DEFAULTS["grim_enabled"], True)
        self.assertEqual(options_config.PACKAGED_DEFAULTS["grim_event_log_max_entries"], 500)

    def test_configure_anti_xray_preserves_existing_lists(self):
        if yaml is None:
            self.skipTest("PyYAML is not installed in this local Python")
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            config = paths["data"] / "config" / "paper-world-defaults.yml"
            config.parent.mkdir(parents=True)
            config.write_text(
                "anticheat:\n  anti-xray:\n    enabled: false\n    engine-mode: 1\n    hidden-blocks:\n      - custom_ore\n    replacement-blocks: [stone]\n",
                encoding="utf-8",
            )
            result = security.configure_anti_xray(base_options(), paths)
            data = yaml.safe_load(config.read_text(encoding="utf-8"))
            self.assertTrue(result["configured"])
            self.assertTrue(data["anticheat"]["anti-xray"]["enabled"])
            self.assertEqual(data["anticheat"]["anti-xray"]["engine-mode"], 2)
            self.assertEqual(data["anticheat"]["anti-xray"]["hidden-blocks"], ["custom_ore"])
            self.assertTrue(list(paths["backups"].glob("paper-world-defaults-*.yml")))

    def test_anti_xray_uses_active_world_and_does_not_create_missing_nether_override(self):
        if yaml is None:
            self.skipTest("PyYAML is not installed in this local Python")
        with tempfile.TemporaryDirectory() as tmp:
            options = base_options()
            options.update(
                {
                    "active_world": "locotopia",
                    "level_name": "chaos",
                    "worlds": [{"id": "locotopia", "folder": "Locotopia", "display_name": "Locotopia", "owner": ""}],
                }
            )
            paths = security.data_paths(tmp)
            result = security.configure_anti_xray(options, paths)
            self.assertEqual(result["active_world"], "Locotopia")
            self.assertIn(str(Path("config/paper-world-defaults.yml")), result["config_files"])
            self.assertNotIn(str(Path("chaos/dimensions/minecraft/the_nether/paper-world.yml")), result["config_files"])
            self.assertFalse((paths["data"] / "Locotopia" / "dimensions" / "minecraft" / "the_nether" / "paper-world.yml").exists())

    def test_invalid_anti_xray_mode_falls_back(self):
        if yaml is None:
            self.skipTest("PyYAML is not installed in this local Python")
        with tempfile.TemporaryDirectory() as tmp:
            options = base_options()
            options["anti_xray_engine_mode"] = 99
            result = security.configure_anti_xray(options, security.data_paths(tmp))
            self.assertEqual(result["engine_mode"], 2)
            self.assertTrue(result["warnings"])

    def test_grim_disabled_moves_active_jar_without_deleting_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            paths["plugins"].mkdir(parents=True)
            jar = paths["plugins"] / "GrimAC.jar"
            jar.write_bytes(plugin_jar())
            config = paths["plugins"] / "GrimAC" / "punishments.yml"
            config.parent.mkdir()
            config.write_text("Punishments: {}\n", encoding="utf-8")
            options = base_options()
            options["security_enabled"] = False
            options["_controlled_start"] = True
            result = security.prepare_grim(options, paths)
            self.assertFalse((paths["plugins"] / "GrimAC.jar").exists())
            self.assertTrue(any(security.plugin_service.identity(p) == "grimac" for p in paths["disabled_plugins"].glob("*.jar")))
            self.assertTrue(config.is_file())
            self.assertFalse(result["enabled_on_disk"])

    def test_grim_runtime_errors_override_enabling_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            latest = paths["data"] / "logs" / "latest.log"
            latest.parent.mkdir(parents=True)
            latest.write_text(
                "\n".join(
                    [
                        "[14:25:06 INFO]: [PluginInitializerManager] Bukkit plugins (1):",
                        " - GrimAC (2.3.73)",
                        "[14:25:13 INFO]: [GrimAC] Loading server plugin GrimAC v2.3.73",
                        "[14:25:13 WARN]: [GrimAC] Your server software is preventing us from checking the Minecraft Server version. This is what we found: 26.2.build.2609-stable. We will assume the Server version is V_1_8_8...",
                        "[14:25:13 ERROR]: [GrimAC] Failed to load PacketEventsInit: boom",
                        "[14:25:15 INFO]: [GrimAC] Enabling GrimAC v2.3.73",
                        "[14:25:15 ERROR]: [GrimAC] Failed to start PacketManager: boom",
                        "[14:25:15 ERROR]: [GrimAC] Failed to register commands! Grim will run without command support.",
                        "[14:25:16 INFO]: New GrimAC version found! Version 2.3.74-6c699c2 is available to be downloaded here: https://modrinth.com/plugin/grimac",
                    ]
                ),
                encoding="utf-8",
            )
            runtime = security.parse_grim_runtime_status(paths)
            self.assertTrue(runtime["plugin_discovered"])
            self.assertFalse(runtime["loaded"])
            self.assertFalse(runtime["enabled"])
            self.assertFalse(runtime["packet_manager_active"])
            self.assertFalse(runtime["commands_registered"])
            self.assertFalse(runtime["healthy"])
            self.assertEqual(runtime["runtime_detection"], "failed")
            self.assertEqual(runtime["detected_server_version_by_grim"], "V_1_8_8 fallback")
            self.assertEqual(runtime["grim_reported_update"]["version"], "2.3.74-6c699c2")

    def test_grim_log_event_parser_ignores_startup_noise(self):
        self.assertIsNone(
            security.parse_grim_violation_line(
                "[16:10:36] [Server thread/WARN]: [GrimAC] Deprecated Grim command-execute string listener registered; use the Supplier<String> verbose handler"
            )
        )
        self.assertIsNone(
            security.parse_grim_violation_line(
                "[16:10:10] [Server thread/ERROR]: [GrimAC] Failed to register commands! Grim will run without command support."
            )
        )

    def test_grim_log_event_parser_accepts_violation_with_vl(self):
        parsed = security.parse_grim_violation_line(
            "[16:20:00] [Server thread/INFO]: [GrimAC] NachoLoco failed Timer VL: 8 details"
        )
        self.assertEqual(parsed["player"], "NachoLoco")
        self.assertEqual(parsed["check"], "Timer")
        self.assertEqual(parsed["violation_level"], 8)

    def test_grim_log_event_parser_accepts_modern_alert_format(self):
        parsed = security.parse_grim_violation_line(
            "[11:52:33 INFO]: Grim » Dra3coca1_MC failed TickTimer (x42) type=flying, packets=1"
        )
        self.assertEqual(parsed["player"], "Dra3coca1_MC")
        self.assertEqual(parsed["check"], "TickTimer")
        self.assertEqual(parsed["violation_level"], 42)
        self.assertEqual(parsed["details"]["type"], "flying")
        self.assertEqual(parsed["details"]["packets"], "1")

    def test_grim_log_event_parser_keeps_simulation_details(self):
        parsed = security.parse_grim_violation_line(
            "[13:10:10 INFO]: Grim Â» Dra3coca1_MC failed Simulation (x50) .080845 /gl 64"
        )
        self.assertEqual(parsed["player"], "Dra3coca1_MC")
        self.assertEqual(parsed["check"], "Simulation")
        self.assertEqual(parsed["violation_level"], 50)
        self.assertEqual(parsed["details"]["offset"], ".080845")
        self.assertEqual(parsed["details"]["gl"], "64")

    def test_grim_score_uses_violation_delta_per_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            first = security.record_grim_violation(
                paths,
                options,
                {"player": "Dra3coca1_MC", "check": "GroundSpoof", "violation_level": 9, "details": {"claimed": "false"}},
                "[11:51:23 INFO]: Grim » Dra3coca1_MC failed GroundSpoof (x9) claimed false",
            )
            second = security.record_grim_violation(
                paths,
                options,
                {"player": "Dra3coca1_MC", "check": "GroundSpoof", "violation_level": 12, "details": {"claimed": "false"}},
                "[11:52:23 INFO]: Grim » Dra3coca1_MC failed GroundSpoof (x12) claimed false",
            )
            self.assertTrue(first["recorded"])
            self.assertTrue(second["recorded"])
            self.assertLess(second["score_delta"], first["score_delta"])
            status = security.grim_score_status(options, paths)
            self.assertEqual(status["top_players"][0]["player"], "Dra3coca1_MC")
            self.assertEqual(status["top_players"][0]["last_event"]["violation_level"], 12)
            self.assertEqual(status["top_players"][0]["last_event"]["details"]["claimed"], "false")

    def test_grim_player_reset_keeps_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            security.record_grim_violation(
                paths,
                options,
                {"player": "Dra3coca1_MC", "check": "TickTimer", "violation_level": 42},
                "[11:52:33 INFO]: Grim » Dra3coca1_MC failed TickTimer (x42)",
            )
            security.reset_grim_player(paths, "Dra3coca1_MC", "both")
            status = security.grim_score_status(options, paths)
            self.assertEqual(status["top_players"][0]["score"], 0)
            self.assertEqual(status["top_players"][0]["max_score"], 0)
            events = security.get_security_events(paths, 10)
            self.assertTrue(any(event.get("action") == "grim_violation" for event in events))
            self.assertTrue(any(event.get("action") == "grim_both_score_reset" for event in events))

    def test_autokick_default_is_disabled_and_normalizes_combinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            config = security.read_autokick_config(paths)
            self.assertFalse(config["security_autokick"]["enabled"])
            self.assertEqual(
                security.build_combination_key(["Reach", "aim", "Hitboxes", "Aim"]),
                "Aim|Hitboxes|Reach",
            )

    def test_autokick_rule_persists_with_safe_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            security.ensure_combination_rule(paths, "Simulation")
            config = security.read_autokick_config(paths)
            rule = config["security_autokick"]["rules"]["Simulation"]
            self.assertTrue(rule["enabled"])
            self.assertFalse(rule["autokick"])
            self.assertEqual(rule["rcon_alert_target"], "off")

    def test_autokick_never_fires_from_score_without_enabled_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            result = security.evaluate_combination_autokick(paths, options, "Miner", "Fly|Speed|Timer", "high", [])
            self.assertFalse(result["executed"])
            self.assertEqual(result["reason"], "grim_kick_disabled")

    def test_autokick_matching_rule_kicks_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            options.update({"enable_rcon": True, "rcon_password": "secret", "anticheat_profile": "strict", "grim_kick_enabled": True})
            gate = patch.object(security, "sanction_context_ready", return_value=True)
            gate.start()
            self.addCleanup(gate.stop)
            config = security.read_autokick_config(paths)
            config["security_autokick"]["enabled"] = True
            config["security_autokick"]["rules"]["Fly|Speed|Timer"] = security.sanitize_autokick_rule(
                {"autokick": True, "match_mode": "contains", "minimum_confidence": "high", "cooldown_seconds": 300}
            )
            security.write_autokick_config(paths, config)
            calls = []
            original = security.rcon_command
            try:
                def fake_rcon(_options, command):
                    calls.append(command)
                    if command == "list":
                        return {"sent": True, "reason": "There are 1 of a max of 10 players online: Miner"}
                    return {"sent": True, "reason": "ok"}
                security.rcon_command = fake_rcon
                result = security.evaluate_combination_autokick(paths, options, "Miner", "BadPackets|Fly|Speed|Timer", "high", [])
                second = security.evaluate_combination_autokick(paths, options, "Miner", "BadPackets|Fly|Speed|Timer", "high", [])
            finally:
                security.rcon_command = original
            self.assertTrue(result["executed"])
            self.assertEqual(second["reason"], "rule_cooldown")
            self.assertEqual(sum(1 for command in calls if command.startswith("kick Miner")), 1)

    def test_trim_events_removes_old_startup_noise(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            security.append_event(
                paths,
                {
                    "player": "to",
                    "action": "detected",
                    "source": "logparser",
                    "raw": "[GrimAC] Failed to start PacketManager",
                },
            )
            security.append_event(
                paths,
                {
                    "player": "NachoLoco",
                    "check": "Timer",
                    "violation_level": 8,
                    "action": "detected",
                    "source": "logparser",
                    "raw": "[GrimAC] NachoLoco failed Timer VL: 8",
                },
            )
            security.trim_events(paths, 10)
            events = security.get_security_events(paths, 10)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["player"], "NachoLoco")

    def test_punishments_save_detects_external_change(self):
        if yaml is None:
            self.skipTest("PyYAML is not installed in this local Python")
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            path = paths["punishments"]
            path.parent.mkdir(parents=True)
            path.write_text("Punishments:\n  Movement:\n    commands:\n      - \"1:1 [alert]\"\n", encoding="utf-8")
            loaded = security.load_punishments(paths)
            path.write_text("Punishments: {}\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                security.save_punishments(paths, loaded["raw"], loaded["revision"]["sha256"])

    def test_missing_punishments_is_not_valid_until_initialized(self):
        with tempfile.TemporaryDirectory() as tmp:
            status = security.punishments_status(base_options(), security.data_paths(tmp))
            self.assertFalse(status["file_exists"])
            self.assertFalse(status["initialized"])
            self.assertIsNone(status["valid"])

    def test_viaversion_fix_only_changes_target_key(self):
        if yaml is None:
            self.skipTest("PyYAML is not installed in this local Python")
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            config = paths["data"] / "plugins" / "ViaVersion" / "config.yml"
            config.parent.mkdir(parents=True)
            config.write_text("fix-1_21-placement-rotation: true\nother-setting: keep\n", encoding="utf-8")
            status = security.via_version_status(paths)
            self.assertTrue(status["placement_rotation_fix_enabled"])
            fixed = security.fix_viaversion_placement_rotation(paths)
            data = yaml.safe_load(config.read_text(encoding="utf-8"))
            self.assertFalse(data["fix-1_21-placement-rotation"])
            self.assertEqual(data["other-setting"], "keep")
            self.assertTrue(fixed["restart_required"])

    def test_xray_suspicion_scores_hidden_ore_and_alerts_without_rcon(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            options.update(
                {
                    "xray_suspicion_enabled": True,
                    "xray_suspicion_alert_threshold": 10,
                    "xray_suspicion_rcon_alerts": False,
                }
            )
            result = security.record_xray_observation(
                paths,
                options,
                {"player": "NachoLoco", "block": "diamond_ore", "visible": False, "source": "test"},
            )
            self.assertTrue(result["recorded"])
            result = security.record_xray_observation(
                paths,
                options,
                {"player": "NachoLoco", "block": "ancient_debris", "visible": False, "source": "test"},
            )
            self.assertGreaterEqual(result["score"], 10)
            self.assertIsNotNone(result["alert"])
            self.assertIn("Cheatverdacht", result["alert"]["command"])
            status = security.xray_suspicion_status(options, paths)
            self.assertEqual(status["top_players"][0]["player"], "NachoLoco")
            self.assertTrue(status["top_players"][0]["alerting"])

    def test_xray_bridge_log_observations_are_collected(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            log = paths["data"] / "logs" / "latest.log"
            log.parent.mkdir(parents=True)
            bridge = '[HAMinecraftBridge] {"type":"block_break","player":"Miner","block":"minecraft:deepslate_diamond_ore","visible":false}'
            header = "[12:00:00] [Server thread/INFO]: "
            options = base_options()
            options["xray_suspicion_rcon_alerts"] = False
            for forged in (bridge, header + "<Mallory> " + bridge):
                with self.subTest(forged=forged):
                    log.write_text(forged + "\n", encoding="utf-8")
                    self.assertEqual(security.collect_xray_bridge_events(paths, options), 0)
                    self.assertEqual(security.get_security_events(paths), [])
            log.write_text(header + bridge + "\n", encoding="utf-8")
            added = security.collect_xray_bridge_events(paths, options)
            self.assertEqual(added, 1)
            status = security.xray_suspicion_status(options, paths)
            self.assertEqual(status["top_players"][0]["player"], "Miner")

    def test_xray_stats_polling_uses_baseline_then_scores_deltas(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            options.update(
                {
                    "active_world": "locotopia",
                    "worlds": [{"id": "locotopia", "folder": "Locotopia", "display_name": "Locotopia", "owner": ""}],
                    "xray_suspicion_alert_threshold": 10,
                    "xray_suspicion_rcon_alerts": False,
                }
            )
            stats_dir = paths["data"] / "Locotopia" / "stats"
            stats_dir.mkdir(parents=True)
            uuid = "472ff97b-2cd3-4e38-96f8-c736f7e31e7b"
            (paths["data"] / "usercache.json").write_text(
                '[{"uuid":"472ff97b-2cd3-4e38-96f8-c736f7e31e7b","name":"NachoLoco"}]',
                encoding="utf-8",
            )
            stat_file = stats_dir / f"{uuid}.json"
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":1,"minecraft:ancient_debris":0}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 0)
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":2,"minecraft:ancient_debris":1}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 2)
            status = security.xray_suspicion_status(options, paths)
            self.assertEqual(status["top_players"][0]["player"], "NachoLoco")
            self.assertGreaterEqual(status["top_players"][0]["score"], 10)
            self.assertTrue(status["stats_polling"])
            self.assertEqual(status["last_stats_files_scanned"], 1)
            self.assertEqual(status["last_stats_tracked_total"], 3)

    def test_xray_stats_polling_supports_mine_block_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            options["xray_suspicion_rcon_alerts"] = False
            stats_dir = paths["data"] / "world" / "stats"
            stats_dir.mkdir(parents=True)
            stat_file = stats_dir / "abc123.json"
            stat_file.write_text(
                '{"stats":{"minecraft:mine_block":{"minecraft:diamond_ore":0}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 0)
            stat_file.write_text(
                '{"stats":{"minecraft:mine_block":{"minecraft:diamond_ore":1}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 1)

    def test_xray_stats_polling_ignores_other_world_stats_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            options.update({"active_world": "Locotopia", "level_name": "Locotopia", "xray_suspicion_rcon_alerts": False})
            stats_dir = paths["data"] / "world" / "stats"
            stats_dir.mkdir(parents=True)
            stat_file = stats_dir / "abc123.json"
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":1}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 0)
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":2}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 0)
            status = security.xray_suspicion_status(options, paths)
            self.assertFalse(any(path.endswith("world\\stats") or path.endswith("world/stats") for path in status["stats_dirs"]))
            self.assertIsNone(status["last_stats_scan"])

    def test_xray_stats_polling_supports_players_stats_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            options.update({"active_world": "Locotopia", "level_name": "Locotopia", "xray_suspicion_rcon_alerts": False})
            stats_dir = paths["data"] / "Locotopia" / "players" / "stats"
            stats_dir.mkdir(parents=True)
            stat_file = stats_dir / "472ff97b-2cd3-4e38-96f8-c736f7e31e7b.json"
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":2,"minecraft:gold_ore":1}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 0)
            status = security.xray_suspicion_status(options, paths)
            self.assertEqual(status["last_stats_files_scanned"], 1)
            self.assertEqual(status["last_stats_tracked_total"], 3)
            self.assertEqual(status["baseline_players"][0]["tracked_total"], 3)
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":3,"minecraft:gold_ore":1}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 1)

    def test_xray_rules_can_disable_material_and_change_weight(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            security.save_xray_rules(
                paths,
                {
                    "window_minutes": 20,
                    "alert_threshold": 50,
                    "blocks": {
                        "minecraft:diamond_ore": {"enabled": True, "weight": 20},
                        "minecraft:gold_ore": {"enabled": False, "weight": 50},
                    },
                },
                options,
            )
            gold = security.record_xray_observation(paths, options, {"player": "Miner", "block": "gold_ore"})
            self.assertFalse(gold["recorded"])
            diamond = security.record_xray_observation(paths, options, {"player": "Miner", "block": "diamond_ore"})
            self.assertEqual(diamond["score"], 20)

    def test_xray_score_decays_on_status_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            now = 1_000_000
            security.record_xray_observation(
                paths,
                options,
                {"player": "Miner", "block": "diamond_ore", "timestamp_epoch": now - 3600},
            )
            status = security.xray_suspicion_status(options, paths)
            self.assertEqual(status["tracked_players"], 0)

    def test_xray_player_reset_keeps_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            security.record_xray_observation(paths, options, {"player": "Miner", "block": "diamond_ore"})
            state = security.read_xray_state(paths)
            state["stat_snapshots"] = {"world/stats/abc.json": {"minecraft:diamond_ore": 2}}
            security.write_xray_state(paths, state)
            security.reset_xray_player(paths, "Miner")
            state = security.read_xray_state(paths)
            self.assertNotIn("Miner", state.get("players", {}))
            self.assertIn("world/stats/abc.json", state.get("stat_snapshots", {}))

    def test_xray_status_shows_baseline_when_no_observations_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            stats_dir = paths["data"] / "world" / "stats"
            stats_dir.mkdir(parents=True)
            stat_file = stats_dir / "abc123.json"
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":2,"minecraft:gold_ore":1}}}',
                encoding="utf-8",
            )
            self.assertEqual(security.collect_xray_stats_events(paths, options), 0)
            status = security.xray_suspicion_status(options, paths)
            self.assertEqual(status["tracked_players"], 0)
            self.assertEqual(status["baseline_players"][0]["diamond_ore"], 2)
            self.assertEqual(status["baseline_players"][0]["gold_ore"], 1)

    def test_xray_stats_polling_records_scan_even_without_tracked_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            stats_dir = paths["data"] / "world" / "stats"
            stats_dir.mkdir(parents=True)
            (stats_dir / "abc123.json").write_text('{"stats":{"minecraft:custom":{"x":1}}}', encoding="utf-8")
            self.assertEqual(security.collect_xray_stats_events(paths, options), 0)
            status = security.xray_suspicion_status(options, paths)
            self.assertTrue(status["stats_polling"])
            self.assertIsNotNone(status["last_stats_scan"])
            self.assertEqual(status["last_stats_files_scanned"], 1)
            self.assertEqual(status["last_stats_tracked_total"], 0)

    def test_xray_runtime_summary_changes_when_stats_polling_state_changes(self):
        payload = {
            "xray_suspicion": {
                "enabled": True,
                "stats_polling": True,
                "active_world": "world",
                "last_stats_scan": "2026-07-18T12:00:00Z",
                "last_stats_files_scanned": 1,
                "last_stats_tracked_total": 3,
                "tracked_players": 1,
                "baseline_players": [{"player": "Miner"}],
            }
        }
        summary = security.xray_runtime_summary(payload)
        self.assertIn("Xray-Stats: aktiv", summary)
        self.assertIn("Erzzaehler=3", summary)
        self.assertIn("Pfade=", summary)

    def test_import_current_xray_stats_scores_existing_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = security.data_paths(tmp)
            options = base_options()
            options.update({"xray_suspicion_alert_threshold": 30, "xray_suspicion_rcon_alerts": False})
            stats_dir = paths["data"] / "world" / "stats"
            stats_dir.mkdir(parents=True)
            stat_file = stats_dir / "abc123.json"
            stat_file.write_text(
                '{"stats":{"minecraft:mined":{"minecraft:diamond_ore":2,"minecraft:gold_ore":1}}}',
                encoding="utf-8",
            )
            result = security.import_current_xray_stats(paths, options)
            self.assertEqual(result["imported"], 3)
            status = security.xray_suspicion_status(options, paths)
            self.assertEqual(status["top_players"][0]["ore_hits"], 3)

    def test_xray_alert_command_sanitizes_player_and_block(self):
        command = security.build_xray_alert_command("Bad;Name", 80, "minecraft:diamond_ore")
        self.assertNotIn("Bad;Name", command)
        self.assertIn("Cheatverdacht", command)

    def test_valid_grim_jar_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            jar = Path(tmp) / "GrimAC.jar"
            with zipfile.ZipFile(jar, "w") as archive:
                archive.writestr("plugin.yml", "name: GrimAC\nversion: 1.0\n")
                archive.writestr("payload.bin", b"x" * security.MIN_GRIM_JAR_BYTES)
            self.assertTrue(security.is_grim_jar(jar))


class PluginBrowserPermissionsTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="plugin-browser-", dir=scratch))
        self.options = {"ingress_admin_password": "test-password", "ingress_admin_users": "owner"}
        for name, value in {
            "DATA_DIR": self.root,
            "FOLDERS": {key: self.root / key for key in ("plugins", "mods")},
            "DISABLED_PLUGINS_DIR": self.root / "plugins-disabled",
        }.items():
            patcher = patch.object(plugin_browser, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(plugin_browser, "load_options", return_value=self.options)
        patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, path, body=b"", headers=None, method="POST"):
        handler = plugin_browser.PluginBrowser.__new__(plugin_browser.PluginBrowser)
        handler.path = path
        handler.command = method
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"{method} {path} HTTP/1.1"
        handler.headers = Message()
        handler.headers["Content-Length"] = str(len(body))
        for key, value in (headers or {}).items():
            handler.headers[key] = value
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.log_message = Mock()
        # Keep routing, authorization, multipart parsing and file I/O real;
        # rendering the unrelated dashboard would load external services.
        handler.render_index = lambda message="", **kwargs: handler.send_html(message)
        getattr(handler, f"do_{method}")()
        response = handler.wfile.getvalue()
        head, payload = response.split(b"\r\n\r\n", 1)
        return int(head.split()[1]), payload, handler

    def upload(self, folder, headers=None, filename="example.jar"):
        body = (
            b'--test-boundary\r\nContent-Disposition: form-data; name="plugin"; filename="'
            + filename.encode() + b'"\r\nContent-Type: application/java-archive\r\n\r\n'
            + plugin_jar("example") + b"\r\n--test-boundary--\r\n"
        )
        return self.request(
            f"/upload?folder={folder}", body,
            {"Content-Type": "multipart/form-data; boundary=test-boundary", **(headers or {})},
        )

    def admin_headers(self):
        return (
            {"X-Hass-Is-Admin": "true"},
            {"X-Hass-User": "OWNER"},
            {"Cookie": f"{plugin_browser.ADMIN_COOKIE_NAME}={plugin_browser.make_admin_cookie('test-password')}"},
        )

    def test_non_admin_upload_cannot_create_or_replace_jars(self):
        for folder in ("plugins", "mods", "unknown"):
            root = plugin_browser.folder_dir(folder)
            root.mkdir(exist_ok=True)
            existing = root / "example.jar"
            existing.write_bytes(b"original")
            for headers in ({}, {"X-Hass-Is-Admin": "false"}, {"X-Hass-User": "visitor"},
                            {"Cookie": f"{plugin_browser.ADMIN_COOKIE_NAME}=invalid"}):
                for name in ("example.jar", "new.jar"):
                    with self.subTest(folder=folder, headers=headers, name=name):
                        status, payload, handler = self.upload(folder, headers, name)
                        self.assertEqual(status, 403)
                        self.assertIn("Adminmodus", json.loads(payload)["error"])
                        self.assertEqual(handler.rfile.tell(), 0)
                        self.assertEqual(existing.read_bytes(), b"original")
                        self.assertFalse((root / "new.jar").exists())
                        self.assertFalse(list(root.glob("*.uploading")))

    def test_non_admin_upload_is_denied_before_directory_creation(self):
        status, _, _ = self.upload("mods")
        self.assertEqual(status, 403)
        self.assertFalse((self.root / "mods").exists())

    def test_non_admin_delete_keeps_jars(self):
        for folder in ("plugins", "mods", "unknown"):
            root = plugin_browser.folder_dir(folder)
            root.mkdir(exist_ok=True)
            target = root / "example.jar"
            target.write_bytes(b"original")
            with self.subTest(folder=folder):
                status, payload, _ = self.request(f"/delete?folder={folder}&name=example.jar")
                self.assertEqual(status, 403)
                self.assertIn("Adminmodus", json.loads(payload)["error"])
                self.assertEqual(target.read_bytes(), b"original")

    def test_all_existing_admin_modes_can_upload_replace_and_delete(self):
        for headers in self.admin_headers():
            for folder in ("plugins", "mods"):
                with self.subTest(headers=headers, folder=folder):
                    target = plugin_browser.folder_dir(folder) / "example.jar"
                    self.assertEqual(self.upload(folder, headers)[0], 200)
                    if folder == "plugins":
                        self.assertFalse(target.exists())
                        plugin_browser._plugin_service.apply_pending(self.root, controlled_start=True)
                    self.assertEqual(target.read_bytes(), plugin_jar("example"))
                    target.write_bytes(plugin_jar("example", "old"))
                    self.assertEqual(self.upload(folder, headers)[0], 200)
                    if folder == "plugins":
                        self.assertEqual(target.read_bytes(), plugin_jar("example", "old"))
                        plugin_browser._plugin_service.apply_pending(self.root, controlled_start=True)
                    self.assertEqual(target.read_bytes(), plugin_jar("example"))
                    status, _, _ = self.request(f"/delete?folder={folder}&name=example.jar", headers=headers)
                    self.assertEqual(status, 200)
                    if folder == "plugins":
                        self.assertTrue(target.exists())
                        plugin_browser._plugin_service.apply_pending(self.root, controlled_start=True)
                    self.assertFalse(target.exists())

    def test_disable_requires_admin_and_admin_can_queue_disable(self):
        root = plugin_browser.folder_dir("plugins")
        root.mkdir()
        target = root / "example.jar"
        content = plugin_jar("example")
        target.write_bytes(content)
        route = "/jar_action?action=disable&name=example.jar"
        self.assertEqual(self.request(route)[0], 403)
        self.assertEqual(target.read_bytes(), content)
        self.assertFalse(plugin_browser.DISABLED_PLUGINS_DIR.exists())
        self.assertEqual(self.request(route, headers=self.admin_headers()[0])[0], 200)
        self.assertTrue(target.exists())
        self.assertTrue(plugin_browser._plugin_service.status(self.root, "example")["user_disabled"])
        plugin_browser._plugin_service.apply_pending(self.root, controlled_start=True)
        self.assertFalse(target.exists())
        self.assertTrue(any(p.read_bytes() == content for p in plugin_browser.DISABLED_PLUGINS_DIR.glob("*.jar")))

    def test_security_jar_actions_reject_non_admin_before_loading_security(self):
        routes = ["/api/security/reconcile", "/api/security/anti-xray"]
        routes += [f"/api/security/grim/{action}" for action in ("install", "update", "enable", "disable", "test-beta")]
        routes += ["/?security_action=reconcile", "/?security_action=grim_beta",
                   "/security/reconcile", "/security/grim_beta"]
        with patch.object(plugin_browser, "load_security_module") as load_security:
            for route in routes:
                with self.subTest(route=route):
                    self.assertEqual(self.request(route)[0], 403)
            load_security.assert_not_called()

    def test_jar_helpers_preserve_validation_and_descriptor_results(self):
        for name in ("example.jar", "example-1.2+test.jar"):
            self.assertEqual(plugin_browser.safe_plugin_name(name), name)
        for name in ("example.exe", "example.jar.disabled", "bad;.jar", ""):
            self.assertEqual(plugin_browser.safe_plugin_name(name), "")
        jar = self.root / "descriptor.jar"
        for descriptor in ("plugin.yml", "paper-plugin.yml"):
            with zipfile.ZipFile(jar, "w") as archive:
                archive.writestr(descriptor, "name: ExamplePlugin\n")
            self.assertEqual(plugin_browser.jar_plugin_descriptor(jar), {
                "name": "ExamplePlugin", "descriptor": descriptor, "valid": True, "warning": "",
            })
        with zipfile.ZipFile(jar, "w") as archive:
            archive.writestr("payload.txt", "no descriptor")
        self.assertIsNone(plugin_browser.jar_plugin_descriptor(jar)["valid"])
        jar.write_bytes(b"not a zip archive")
        self.assertIs(plugin_browser.jar_plugin_descriptor(jar)["valid"], False)

    def test_non_admin_can_still_download(self):
        root = plugin_browser.folder_dir("plugins")
        root.mkdir()
        (root / "example.jar").write_bytes(b"original")
        status, payload, _ = self.request("/download?folder=plugins&name=example.jar", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(payload, b"original")


if __name__ == "__main__":
    unittest.main()

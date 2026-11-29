#!/usr/bin/env python3
"""Etappe 3: confirmed sanction context for Grim VL kicks (offline, deterministic clock).

Scratch directories stay under .hasec-tmp for HASEC cleanup.
"""
import importlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
sys.path.insert(0, str(LIB))
sys.path.insert(0, str(ROOT / "tests"))
security = importlib.import_module("security")
from test_security_etappe23 import jar  # noqa: E402  (real descriptor JAR)

NOW = time.mktime((2026, 11, 29, 12, 0, 0, 0, 0, -1))
DAY = 86400
JAVA_UUID = "069a79f4-44e9-4726-a5be-fca90e38aaf5"      # version 4 (Mojang online mode)
OFFLINE_UUID = "5d8c9f2e-1b3a-3c4d-8e5f-6a7b8c9d0e1f"   # version 3 (offline/name based)
FLOODGATE_UUID = "00000000-0000-0000-0009-01f64f65c7c3"


def ts(age):
    return time.strftime("%H:%M:%S", time.localtime(NOW - age))


def server(age, body, level="INFO", thread="Server thread"):
    return f"[{ts(age)}] [{thread}/{level}]: {body}"


def auth(age, player, uuid_value):
    return f"[{ts(age)}] [User Authenticator #1/INFO]: UUID of player {player} is {uuid_value}"


def bridge(age, payload):
    return server(age, "[HAMinecraftBridge] " + json.dumps(payload, separators=(",", ":")))


def grim(age, player, check, vl=20):
    return server(age, f"[GrimAC] {player} failed {check} (x{vl})")


class SecurityEtappe3Tests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".hasec-tmp"
        scratch.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="etappe3-", dir=scratch))
        self.data = self.root / "data"
        self.paths = security.data_paths(self.data)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.backups = self.root / "backups"
        self.commands = self.root / "commands"
        self.commands.mkdir()
        self.control = self.root / "control-state"
        self.control.write_text("running\n", encoding="utf-8")
        self.pending = self.root / "pending-slot"
        env = patch.dict(os.environ, {
            "DATA_DIR": str(self.data),
            "RUNTIME_DATA_DIR": str(self.runtime),
            "BACKUP_DIR": str(self.backups),
            "MINECRAFT_CONTROL_STATE_FILE": str(self.control),
            "MINECRAFT_PENDING_SLOT_FILE": str(self.pending),
            "MINECRAFT_COMMAND_DIR": str(self.commands),
        })
        env.start()
        self.addCleanup(env.stop)
        network = patch.object(security.urllib.request, "urlopen", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)
        self.now = NOW
        clock = patch.object(security, "security_now", new=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.commands_sent = []
        rcon = patch.object(security, "rcon_command", side_effect=self.fake_rcon)
        rcon.start()
        self.addCleanup(rcon.stop)

        (self.data / "plugins").mkdir(parents=True)
        (self.data / "plugins/GrimAC.jar").write_bytes(jar())
        (self.data / "server.properties").write_text("online-mode=true\n", encoding="utf-8")
        (self.data / "ops.json").write_text("[]\n", encoding="utf-8")
        self.log = self.data / "logs/latest.log"
        self.log.parent.mkdir(parents=True)
        self.log.write_text("", encoding="utf-8")
        self.options = {"server_type": "PAPER", "minecraft_version": "1.21", "active_world": "world",
                        "anticheat_profile": "strict", "security_enabled": True, "grim_enabled": True,
                        "grim_kick_enabled": True, "grim_kick_threshold": 15,
                        "enable_rcon": True, "rcon_password": "test-only"}
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["enabled"] = True
        security.write_autokick_config(self.paths, config)
        # Learning phase started eight days ago (persisted state file).
        security.observe_learning_phase(self.paths, self.options, NOW - 8 * DAY)
        # Cursor baseline on the empty log; later appends are evaluated.
        security.collect_grim_log_events(self.paths, self.options)

    # ------------------------------------------------------------------ helpers
    def fake_rcon(self, _options, command):
        self.commands_sent.append(command)
        if command == "list":
            return {"sent": True, "reason": "There are 2 of a max of 10 players online: Alice, .Bob"}
        return {"sent": True, "reason": "ok"}

    def kicks(self):
        return [command for command in self.commands_sent if command.lower().startswith("kick")]

    def context(self, player="Alice", uuid_value=JAVA_UUID, **overrides):
        payload = {"type": "player_context", "player": player, "uuid": uuid_value, "platform": "java",
                   "floodgate": False, "geyser": False, "exempt": False, "op": False, "ping_ms": 40}
        payload.update(overrides)
        return {key: value for key, value in payload.items() if value is not ...}

    def scenario(self, player="Alice", uuid_value=JAVA_UUID, auth_age=240, join_age=239,
                 grims=((80, "Fly"), (40, "Reach"), (2, "Fly")), context=None, performance=None,
                 extra=(), with_auth=True, with_context=True, with_performance=True):
        entries = []
        if with_auth:
            entries.append((auth_age, auth(auth_age, player, uuid_value)))
        if join_age is not None:
            entries.append((join_age, server(join_age, f"{player} joined the game")))
        ctx = self.context(player, uuid_value, **(context or {}))
        perf = {"type": "server_performance", "tps": 19.98, "mspt": 12.5, **(performance or {})}
        for age in (90, 45, 4):
            if with_context:
                entries.append((age + 0.5, bridge(age, ctx)))
            if with_performance:
                entries.append((age + 0.5, bridge(age, perf)))
        for age, check in grims:
            entries.append((age, grim(age, player, check)))
        entries.extend(extra)
        entries.sort(key=lambda item: -item[0])
        return [text for _age, text in entries]

    def feed(self, lines):
        with self.log.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("".join(text + "\n" for text in lines))
        security.collect_grim_log_events(self.paths, self.options)

    def gate(self, player="Alice", options=None):
        return security.sanction_context_ready(self.paths, options or self.options, player)

    def assert_blocked(self, reason, player="Alice", options=None):
        decision = self.gate(player, options)
        self.assertFalse(decision)
        self.assertEqual(decision["reason"], reason)
        self.assertEqual(self.kicks(), [])
        return decision

    # ------------------------------------------------------------------ positive case
    def test_all_confirmed_strict_kicks_once_never_bans(self):
        self.feed(self.scenario())
        self.assertEqual(len(self.kicks()), 1, self.commands_sent)
        self.assertTrue(self.kicks()[0].startswith("kick Alice "))
        lowered = [command.lower() for command in self.commands_sent]
        self.assertFalse(any(command.startswith(("ban", "minecraft:ban", "ban-ip", "say", "tellraw")) for command in lowered))
        decision = self.gate()
        self.assertTrue(decision)
        self.assertEqual(decision["reason"], "context_confirmed")
        events = security.get_security_events(self.paths, 200)
        executed = [event for event in events if event.get("action") == "autokick_executed"]
        self.assertEqual(len(executed), 1)

    def test_decision_is_machine_readable_and_explains_block(self):
        self.feed(self.scenario(grims=((80, "Fly"), (40, "Reach"))))
        decision = self.gate()
        self.assertEqual(decision["ready"], False)
        self.assertIsInstance(decision["reason"], str)
        json.dumps(dict(decision))
        result = security.evaluate_grim_sanction(self.paths, self.options, "Alice", vl=20)
        self.assertFalse(result["executed"])
        self.assertEqual(result["reason"], "context_not_confirmed")
        self.assertEqual(result["context_reason"], "event_stale")
        events = security.get_security_events(self.paths, 5)
        self.assertEqual(events[0]["details"]["context_reason"], "event_stale")

    # ------------------------------------------------------------------ profile / switch
    def test_balanced_and_off_never_kick(self):
        for profile in ("balanced", "off"):
            with self.subTest(profile=profile):
                options = {**self.options, "anticheat_profile": profile}
                self.options = options
                self.feed(self.scenario())
                result = security.evaluate_grim_sanction(self.paths, options, "Alice", vl=99)
                self.assertFalse(result["executed"])
                self.assertEqual(result["reason"], "grim_kick_disabled")
                self.assert_blocked("profile_not_strict", options=options)

    def test_kick_switch_false_never_kicks(self):
        self.options = {**self.options, "grim_kick_enabled": False}
        self.feed(self.scenario())
        result = security.evaluate_grim_sanction(self.paths, self.options, "Alice", vl=99)
        self.assertEqual(result["reason"], "grim_kick_disabled")
        self.assert_blocked("grim_kick_disabled")

    def test_xray_never_sanctionable(self):
        self.feed(self.scenario())
        self.commands_sent.clear()
        result = security.evaluate_grim_sanction(self.paths, self.options, "Alice", key="Xray")
        self.assertEqual(result["reason"], "xray_not_sanctionable")
        self.assertEqual(self.kicks(), [])

    # ------------------------------------------------------------------ Java / Bedrock
    def test_floodgate_prefix_never_sanctioned(self):
        self.feed(self.scenario(player=".Bob"))
        self.assert_blocked("bedrock_floodgate_prefix", player=".Bob")

    def test_configured_floodgate_prefix_never_sanctioned(self):
        config = self.data / "plugins/floodgate/config.yml"
        config.parent.mkdir(parents=True)
        config.write_text("username-prefix: 'BE_'\n", encoding="utf-8")
        self.feed(self.scenario(player="BE_Bob"))
        self.assert_blocked("bedrock_floodgate_prefix", player="BE_Bob")

    def test_unreadable_floodgate_config_is_unknown(self):
        config = self.data / "plugins/floodgate/config.yml"
        config.parent.mkdir(parents=True)
        config.write_text("username-prefix: [unclosed\n", encoding="utf-8")
        self.feed(self.scenario())
        self.assert_blocked("bedrock_prefix_unknown")

    def test_floodgate_uuid_never_sanctioned(self):
        self.feed(self.scenario(uuid_value=FLOODGATE_UUID))
        self.assert_blocked("bedrock_floodgate_uuid")

    def test_geyser_and_floodgate_log_markers_block(self):
        markers = [
            "[Geyser-Spigot] BobBedrock (logged in as: Alice) has connected to the Java server",
            "[floodgate] Floodgate player logged in as Alice joined",
        ]
        for marker in markers:
            with self.subTest(marker=marker):
                self.feed(self.scenario(extra=[(100, server(100, marker))]))
                self.assert_blocked("bedrock_geyser_detected")

    def test_bridge_reported_bedrock_blocks(self):
        for flags in ({"floodgate": True}, {"geyser": True}, {"platform": "bedrock"}):
            with self.subTest(flags=flags):
                self.feed(self.scenario(context=flags))
                self.assert_blocked("bedrock_bridge_reported")

    def test_unknown_platform_is_not_java(self):
        for platform in ("unknown", ..., ""):
            with self.subTest(platform=platform):
                self.feed(self.scenario(context={"platform": platform}))
                self.assert_blocked("java_unconfirmed")

    def test_missing_client_context_blocks(self):
        self.feed(self.scenario(with_context=False))
        self.assert_blocked("client_context_missing")

    def test_stale_client_context_blocks(self):
        self.feed(self.scenario())
        self.commands_sent.clear()
        self.now = NOW + 120
        self.assert_blocked("client_context_missing")

    def test_missing_authenticated_uuid_blocks(self):
        self.feed(self.scenario(with_auth=False))
        self.assert_blocked("java_unconfirmed_no_uuid")

    def test_offline_uuid_version_blocks(self):
        self.feed(self.scenario(uuid_value=OFFLINE_UUID))
        self.assert_blocked("java_unconfirmed_uuid_version")

    def test_offline_mode_blocks(self):
        (self.data / "server.properties").write_text("online-mode=false\n", encoding="utf-8")
        self.feed(self.scenario())
        self.assert_blocked("java_unconfirmed_offline_mode")

    def test_context_uuid_mismatch_blocks(self):
        self.feed(self.scenario(context={"uuid": "169a79f4-44e9-4726-a5be-fca90e38aaf5"}))
        self.assert_blocked("java_unconfirmed")

    def test_unknown_player_session_blocks(self):
        self.feed(self.scenario())
        self.commands_sent.clear()
        self.assert_blocked("player_session_unknown", player="Carol")

    def test_left_player_session_blocks(self):
        self.feed(self.scenario(grims=((80, "Fly"), (40, "Reach")), extra=[(3, server(3, "Alice left the game"))]))
        self.assert_blocked("player_session_unknown")

    # ------------------------------------------------------------------ bypass
    def test_operator_bypass_blocks(self):
        (self.data / "ops.json").write_text(json.dumps([{"uuid": JAVA_UUID, "name": "Alice", "level": 4}]), encoding="utf-8")
        self.feed(self.scenario())
        self.assert_blocked("bypass_operator")

    def test_exempt_or_op_flag_blocks(self):
        for flags in ({"exempt": True}, {"op": True}):
            with self.subTest(flags=flags):
                self.feed(self.scenario(context=flags))
                self.assert_blocked("bypass_exempt")

    def test_bypass_unknown_blocks(self):
        self.feed(self.scenario(context={"exempt": ...}))
        self.assert_blocked("bypass_unconfirmed")

    def test_missing_ops_file_is_unconfirmed(self):
        (self.data / "ops.json").unlink()
        self.feed(self.scenario())
        self.assert_blocked("bypass_unconfirmed")

    # ------------------------------------------------------------------ lag / ping
    def test_cant_keep_up_blocks(self):
        line = server(100, "Can't keep up! Is the server overloaded? Running 2500ms or 50 ticks behind", level="WARN")
        self.feed(self.scenario(extra=[(100, line)]))
        self.assert_blocked("server_lag")

    def test_low_tps_or_high_mspt_blocks(self):
        for performance in ({"tps": 15.0}, {"mspt": 80.0}):
            with self.subTest(performance=performance):
                self.feed(self.scenario(performance=performance))
                self.assert_blocked("server_lag")

    def test_missing_performance_is_unconfirmed(self):
        self.feed(self.scenario(with_performance=False))
        self.assert_blocked("lag_unconfirmed")

    def test_high_ping_blocks(self):
        self.feed(self.scenario(context={"ping_ms": 450}))
        self.assert_blocked("ping_high")

    def test_missing_ping_is_unconfirmed(self):
        self.feed(self.scenario(context={"ping_ms": ...}))
        self.assert_blocked("ping_unconfirmed")

    # ------------------------------------------------------------------ grace periods
    def test_join_grace_blocks(self):
        self.feed(self.scenario(auth_age=21, join_age=20, grims=((10, "Fly"), (2, "Reach"))))
        self.assert_blocked("join_grace")

    def test_respawn_grace_blocks(self):
        respawn = bridge(10, {"type": "player_respawn", "player": "Alice"})
        self.feed(self.scenario(extra=[(10, respawn)]))
        self.assert_blocked("respawn_grace")

    def test_world_change_grace_blocks(self):
        change = bridge(10, {"type": "player_world_change", "player": "Alice", "world": "world_nether"})
        self.feed(self.scenario(extra=[(10, change)]))
        self.assert_blocked("world_change_grace")

    def test_events_inside_grace_do_not_count(self):
        respawn = bridge(45, {"type": "player_respawn", "player": "Alice"})
        self.feed(self.scenario(grims=((80, "Fly"), (40, "Reach"), (2, "Fly")), extra=[(45, respawn)]))
        self.assert_blocked("insufficient_windows")

    # ------------------------------------------------------------------ world / backup / server
    def test_world_change_operation_blocks(self):
        variants = {
            "lock": lambda: (self.runtime / ".ha-world-operation-lock").mkdir(),
            "journal": lambda: (self.runtime / ".ha-world-trash-journal.json").write_text("{}", encoding="utf-8"),
            "reservation": lambda: (self.runtime / ".ha-world-activation-x.json").write_text('{"slot": "w2"}', encoding="utf-8"),
            "pending": lambda: self.pending.write_text("w2", encoding="utf-8"),
            "command": lambda: (self.commands / "1.json").write_text('{"action": "world.activate", "slot": "w2"}', encoding="utf-8"),
        }
        for name, create in variants.items():
            with self.subTest(variant=name):
                self.setUp()
                create()
                self.feed(self.scenario())
                self.assert_blocked("world_change_active")

    def test_backup_lock_blocks(self):
        (self.backups / ".operation-lock").mkdir(parents=True)
        self.feed(self.scenario())
        self.assert_blocked("backup_active")

    def test_server_not_running_blocks(self):
        for state in ("stopping", "starting", ""):
            with self.subTest(state=state):
                self.control.write_text(state, encoding="utf-8")
                self.feed(self.scenario())
                self.assert_blocked("server_state_unconfirmed")

    def test_missing_runtime_root_is_unknown(self):
        with patch.dict(os.environ, {"RUNTIME_DATA_DIR": str(self.root / "missing")}):
            self.feed(self.scenario())
            self.assert_blocked("world_state_unknown")

    # ------------------------------------------------------------------ evidence
    def test_too_few_windows_blocks(self):
        self.feed(self.scenario(grims=((80, "Fly"), (70, "Reach"), (2, "Fly"))))
        self.assert_blocked("insufficient_windows")

    def test_single_check_family_blocks(self):
        self.feed(self.scenario(grims=((80, "Fly"), (40, "Speed"), (2, "Simulation"))))
        self.assert_blocked("insufficient_check_families")

    def test_unknown_check_family_does_not_count(self):
        self.feed(self.scenario(grims=((80, "Fly"), (40, "Mystery"), (2, "Fly"))))
        self.assert_blocked("insufficient_check_families")

    def test_stale_event_never_triggers(self):
        self.feed(self.scenario(grims=((80, "Fly"), (40, "Reach"), (15, "Fly"))))
        self.assert_blocked("event_stale")

    def test_events_outside_horizon_do_not_count(self):
        self.feed(self.scenario(grims=((320, "Fly"), (310, "Reach"), (40, "Reach"), (2, "Fly")), auth_age=400, join_age=399))
        self.assert_blocked("insufficient_windows")

    def test_replayed_old_log_after_restart_triggers_nothing(self):
        # Rotation/restart: the cursor rewinds and old lines are read again.
        lines = self.scenario(grims=((80, "Fly"), (40, "Reach"), (12, "Fly")))
        self.log.write_text("", encoding="utf-8")
        security.atomic_write_json(self.paths["grim_cursor"], {})
        security.collect_grim_log_events(self.paths, self.options)
        self.now = NOW + 600
        self.feed(lines)
        self.assertEqual(self.kicks(), [])

    def test_event_without_log_time_is_not_evidence(self):
        self.feed(self.scenario(grims=((80, "Fly"), (40, "Reach"))))
        security.record_grim_violation(self.paths, self.options, {"player": "Alice", "check": "Fly", "violation_level": 30}, "manual")
        self.assert_blocked("event_stale")

    # ------------------------------------------------------------------ learning phase / clock
    def test_learning_phase_running_blocks(self):
        self.paths["learning_phase"].unlink()
        security.observe_learning_phase(self.paths, self.options, NOW - DAY)
        self.feed(self.scenario())
        self.assert_blocked("learning_phase_active")

    def test_learning_phase_starts_on_first_gate_without_state(self):
        self.paths["learning_phase"].unlink()
        self.feed(self.scenario())
        self.assert_blocked("learning_phase_active")
        state = json.loads(self.paths["learning_phase"].read_text(encoding="utf-8"))
        self.assertEqual(state["started_epoch"], NOW)

    def test_clock_rollback_blocks(self):
        security.observe_learning_phase(self.paths, self.options, NOW + 3600)
        self.feed(self.scenario())
        self.assert_blocked("clock_rollback")

    def test_learning_phase_persists_and_restarts(self):
        root = Path(tempfile.mkdtemp(prefix="etappe3-learning-", dir=ROOT / ".hasec-tmp"))
        paths = security.data_paths(root)
        (root / "plugins").mkdir(parents=True)
        (root / "plugins/GrimAC.jar").write_bytes(jar())
        first = security.observe_learning_phase(paths, self.options, NOW)
        self.assertTrue(first["learning"])
        self.assertEqual(first["started_epoch"], NOW)
        # Simulated restart: fresh path mapping, state only from disk.
        paths = security.data_paths(root)
        later = security.learning_phase_status(paths, NOW + 3 * DAY)
        self.assertEqual(later["started_epoch"], NOW)
        self.assertTrue(later["learning"])
        self.assertTrue(security.observe_learning_phase(paths, self.options, NOW + 3 * DAY)["learning"])
        done = security.observe_learning_phase(paths, self.options, NOW + 7 * DAY + 1)
        self.assertFalse(done["learning"])
        self.assertTrue(done["complete"])
        # Profile off ends the phase record; next activation restarts it.
        off = security.observe_learning_phase(paths, {**self.options, "anticheat_profile": "off"}, NOW + 8 * DAY)
        self.assertFalse(off["active"])
        again = security.observe_learning_phase(paths, self.options, NOW + 9 * DAY)
        self.assertEqual(again["started_epoch"], NOW + 9 * DAY)
        self.assertTrue(again["learning"])
        # Grim removal (reinstallation) restarts it as well.
        security.observe_learning_phase(paths, self.options, NOW + 17 * DAY)
        (root / "plugins/GrimAC.jar").unlink()
        self.assertFalse(security.observe_learning_phase(paths, self.options, NOW + 17 * DAY + 10)["active"])
        (root / "plugins/GrimAC.jar").write_bytes(jar())
        restarted = security.observe_learning_phase(paths, self.options, NOW + 17 * DAY + 20)
        self.assertEqual(restarted["started_epoch"], NOW + 17 * DAY + 20)

    def test_learning_status_rollback_keeps_high_water(self):
        security.observe_learning_phase(self.paths, self.options, NOW + 100)
        status = security.observe_learning_phase(self.paths, self.options, NOW)
        self.assertEqual(status["reason"], "clock_rollback")
        state = json.loads(self.paths["learning_phase"].read_text(encoding="utf-8"))
        self.assertEqual(state["last_seen_epoch"], NOW + 100)

    # ------------------------------------------------------------------ cooldown
    def test_cooldown_blocks_second_kick(self):
        self.feed(self.scenario())
        self.assertEqual(len(self.kicks()), 1)
        result = security.evaluate_grim_sanction(self.paths, self.options, "Alice", vl=30)
        self.assertFalse(result["executed"])
        self.assertEqual(result["reason"], "player_cooldown")
        self.assertEqual(len(self.kicks()), 1)

    def test_cooldown_never_below_policy_minimum(self):
        config = security.read_autokick_config(self.paths)
        config["security_autokick"]["default_cooldown_seconds"] = 10
        security.write_autokick_config(self.paths, config)
        self.feed(self.scenario())
        self.assertEqual(len(self.kicks()), 1)
        self.now = NOW + 60
        perf = {"type": "server_performance", "tps": 20.0, "mspt": 10.0}
        self.feed([bridge(-58, self.context()), bridge(-58, perf), grim(-59, "Alice", "Reach")])
        self.assertTrue(self.gate())
        result = security.evaluate_grim_sanction(self.paths, self.options, "Alice", vl=30)
        self.assertEqual(result["reason"], "player_cooldown")
        self.assertEqual(len(self.kicks()), 1)

    # ------------------------------------------------------------------ status
    def test_status_reports_blocker_without_kicking(self):
        status = security.punishments_status(self.options, self.paths)
        self.assertNotEqual(status.get("addon_kick_blocker"), "context_gate_pending_etappe3")
        overview = security.sanction_context_status(self.options, self.paths)
        self.assertFalse(overview["learning_phase"]["learning"])
        self.assertIn("reason_codes", overview)
        self.assertEqual(self.kicks(), [])


if __name__ == "__main__":
    unittest.main()

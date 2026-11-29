#!/usr/bin/env python3
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
CONTROLLER = ROOT / "minecraft-java/rootfs/usr/local/bin/ha-minecraft"
SENSOR_DIRS = [ROOT / "home-assistant", ROOT / "minecraft-java/rootfs/usr/local/share/ha-minecraft/home-assistant"]
sys.path.insert(0, str(LIB))


def load_module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_directory():
    root = ROOT / ".hasec-tmp"
    root.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="fix-c-", dir=root))


class ControllerStatusTests(unittest.TestCase):
    def run_shell(self, names, script):
        source = CONTROLLER.read_text(encoding="utf-8")
        functions = []
        for name in names:
            match = re.search(rf"^{name}\(\) \{{\n.*?^\}}", source, re.M | re.S)
            self.assertIsNotNone(match, name)
            functions.append(match.group())
        result = subprocess.run(
            [os.environ.get("HA_TEST_BASH", "bash"), "-c", "set -Eeuo pipefail\n" + "\n".join(functions) + "\n" + script],
            cwd=test_directory(), capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result.stdout.strip()

    def test_player_count_unknown_and_known_zero(self):
        for payload, expected in [("{}", "unknown"), ('{"players_online":null}', "unknown"),
                                  ('{"players_online":0}', "0"), ('{"players_online":3}', "3"),
                                  ('{"players_online":-1}', "unknown"), ('{"players_online":"0"}', "unknown"), ('{"players_online":1.5}', "unknown"), ('bad json', "unknown")]:
            with self.subTest(payload=payload):
                result = self.run_shell(["online_player_count"], f"""
server_is_running() {{ return 0; }}
python3() {{ printf '%s\\n' '{payload}'; }}
MC_DATA_DIR=. PERSISTENT_OPTIONS_YAML=options.yaml
online_player_count
""")
                self.assertEqual(result, expected)

    def test_failed_query_is_unknown(self):
        self.assertEqual(self.run_shell(["online_player_count"], """
server_is_running() { return 0; }
python3() { return 1; }
MC_DATA_DIR=. PERSISTENT_OPTIONS_YAML=options.yaml
online_player_count
"""), "unknown")

    def test_idle_timer_requires_continuous_known_zero(self):
        for counts, expected in [("null null null null", ""), ("0 0", "stop:2"),
                                 ("0 null 0 0", "stop:4"), ("0 2 0 0", "stop:4")]:
            with self.subTest(counts=counts):
                result = self.run_shell(["online_player_count", "autopause_loop"], f"""
STOPPING=FALSE AUTOPAUSE_TIMEOUT_SECONDS=60 MC_DATA_DIR=. PERSISTENT_OPTIONS_YAML=options.yaml
COUNTS=({counts})
TICK=0
sleep() {{ TICK=$((TICK + 1)); (( TICK <= ${{#COUNTS[@]}} )); }}
date() {{ printf '%s\\n' "$((TICK * 60))"; }}
server_is_running() {{ return 0; }}
python3() {{ printf '{{"players_online":%s}}\\n' "${{COUNTS[TICK-1]}}"; }}
log() {{ :; }}
write_controller_command() {{ printf '%s:%s\\n' "$1" "$TICK"; }}
autopause_loop
""")
                self.assertEqual(result, expected)

    def test_unknown_blocks_guarded_disruptive_actions(self):
        self.run_shell(["disruptive_action_allowed"], """
BLOCK_DISRUPTIVE_ACTIONS_WHEN_PLAYERS_ONLINE=TRUE
online_player_count() { echo unknown; }
log() { :; }
if disruptive_action_allowed restart; then exit 9; fi
online_player_count() { echo 0; }
disruptive_action_allowed restart
""")

    def test_crash_is_unhealthy_and_intentional_stop_recovers(self):
        self.run_shell(["set_control_state", "control_state", "server_is_running", "reap_server_if_exited",
                        "update_controller_readiness", "stop_server"], """
READY_FILE=ready CONTROL_STATE_FILE=state STOPPING=FALSE SERVER_PID=''
stop_support_loops() { :; }
log() { :; }
set_control_state stopped
update_controller_readiness
test -f ready
SERVER_PID=$$
set_control_state starting
reap_server_if_exited
update_controller_readiness
test -f ready
test "$(control_state)" = starting
(exit 7) &
SERVER_PID=$!
sleep 0.1
reap_server_if_exited
update_controller_readiness
test "$(control_state)" = error
test ! -f ready
test -z "$SERVER_PID"
stop_server manual
update_controller_readiness
test "$(control_state)" = stopped
test -f ready
set_control_state error
update_controller_readiness
test ! -f ready
set_control_state starting
update_controller_readiness
test -f ready
STOPPING=TRUE
update_controller_readiness
test ! -f ready
""")


class SensorStatusTests(unittest.TestCase):
    def sensor(self, folder):
        module = load_module(folder / "minecraft_server_sensor.py")
        module.DATA_DIR = test_directory()
        module.first_config = Mock(return_value=(None, {}))
        module.read_bedrock_status = Mock(return_value={})
        return module

    def test_query_failure_remains_null_in_json_and_mqtt(self):
        mqtt = load_module(LIB / "mqtt_discovery.py")
        for folder in SENSOR_DIRS:
            with self.subTest(folder=folder):
                module = self.sensor(folder)
                module.minecraft_status = Mock(side_effect=OSError("query failed"))
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    module.main()
                for payload in [json.loads(output.getvalue()), mqtt.state_payload(module)]:
                    for key in ["players_online", "players_java", "players_bedrock"]:
                        self.assertIn(key, payload)
                        self.assertIsNone(payload[key])

    def test_missing_ping_count_is_unknown(self):
        for folder in SENSOR_DIRS:
            module = self.sensor(folder)
            for count, expected in [(None, None), (0, 0), (4, 4), (-1, None), (True, None), ("0", None)]:
                status = {"players": {} if count is None else {"online": count}}
                payload = json.dumps(status).encode()
                packet = b"\x00" + module.pack_varint(len(payload)) + payload
                with patch.object(module.socket, "create_connection"), patch.object(module, "read_varint", return_value=len(packet)), patch.object(module, "read_exact", return_value=packet):
                    self.assertEqual(module.minecraft_status("localhost", 25565)["players_online"], expected)

    def test_incomplete_names_do_not_replace_ping_count(self):
        players = load_module(LIB / "player_model.py")
        for count in [None, 0, 4]:
            with patch.object(players, "rcon_list", return_value=None):
                payload = players.load_players(test_directory(), {}, "", count)
            self.assertEqual(payload["players_online"], count)
            self.assertEqual(payload["players_java"], 0 if count == 0 else None)
            self.assertEqual(payload["players_bedrock"], 0 if count == 0 else None)

    def test_legacy_call_preserves_ping_count_when_rcon_unavailable(self):
        players = load_module(LIB / "player_model.py")
        for config in [{}, {"enable_rcon": True, "rcon_password": "test"}]:
            for count, sample in [(0, ""), (4, ""), (4, "Alex")]:
                with self.subTest(config=config, count=count, sample=sample):
                    data = {"online": True, "players_online": count, "player_sample": sample}
                    with patch.object(players.subprocess, "run", side_effect=OSError("unavailable")):
                        # Existing plugin_browser call, deliberately without status_count.
                        payload = players.load_players(test_directory(), config, data.get("player_sample", ""))
                    self.assertNotIn("players_online", payload)
                    data.update(payload)
                    self.assertEqual(data["players_online"], count)

    def test_legacy_call_still_uses_complete_rcon_count(self):
        players = load_module(LIB / "player_model.py")
        for names in [[], ["Alex"]]:
            with patch.object(players, "rcon_list", return_value=names):
                payload = players.load_players(test_directory(), {}, "stale sample")
            self.assertEqual(payload["players_online"], len(names))

    def test_rcon_errors_and_successful_zero_are_distinct(self):
        players = load_module(LIB / "player_model.py")
        self.assertIsNone(players.rcon_list({}))
        self.assertIsNone(players.parse_rcon_list("Error: no response"))
        self.assertEqual(players.parse_rcon_list("There are 0 of a max of 20 players online:"), [])
        self.assertEqual(players.parse_rcon_list("There are 1 of a max of 20 players online: Alex"), ["Alex"])
        config = {"enable_rcon": True, "rcon_password": "test"}
        with patch.object(players.subprocess, "run", side_effect=OSError("unavailable")):
            self.assertIsNone(players.rcon_list(config))

    def test_complete_rcon_and_partial_samples(self):
        players = load_module(LIB / "player_model.py")
        for names, sample, count, expected in [
            (None, "Alex", 4, (4, None, None)),
            (None, "Alex", None, (None, None, None)),
            (None, "Alex", 1, (1, 1, 0)),
            ([], "stale sample", 2, (0, 0, 0)),
            (["Alex"], "", None, (1, 1, 0)),
        ]:
            with self.subTest(names=names, count=count), patch.object(players, "rcon_list", return_value=names):
                payload = players.load_players(test_directory(), {}, sample, count)
                self.assertEqual(tuple(payload[key] for key in ["players_online", "players_java", "players_bedrock"]), expected)

    def test_mqtt_discovery_marks_unknown_counts_unavailable(self):
        import jinja2
        mqtt = load_module(LIB / "mqtt_discovery.py")
        env = jinja2.Environment()
        entities = dict(mqtt.discovery_entities("ha", "minecraft"))
        for key in ["players_online", "players_java", "players_bedrock"]:
            entity = entities[f"ha/sensor/minecraft_java/{key}/config"]
            self.assertEqual(entity["availability_mode"], "all")
            self.assertEqual(entity["availability"][0], {"topic": "minecraft/availability"})
            template = env.from_string(entity["availability"][1]["value_template"])
            for value in [{}, {key: None}, {key: 0}, {key: 3}]:
                self.assertEqual(template.render(value_json=value), "online" if value.get(key) is not None else "offline")

    def test_standalone_world_folder_matches_controller(self):
        worlds = load_module(LIB / "world_manager.py")
        configs = [
            {"active_world": "world-id", "level_name": "World Folder", "worlds": [{"id": "world-id", "folder": "World Folder"}]},
            {"level_name": "MyWorld"}, {},
        ]
        for config in configs:
            data_dir = test_directory()
            expected = worlds.resolve(config, data_dir)
            for folder in SENSOR_DIRS:
                server = self.sensor(folder)
                server.world_manager = None
                self.assertEqual(server.resolve_active_world(config), expected["folder"])
                server.first_config = Mock(return_value=(None, config))
                server.minecraft_status = Mock(side_effect=OSError("offline"))
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    server.main()
                self.assertEqual(json.loads(output.getvalue())["active_world_id"], expected["id"])
                addon = load_module(folder / "minecraft_addon_config_sensor.py")
                addon.world_manager = None
                addon.first_existing_config = Mock(return_value=Path("options.yaml"))
                addon.read_simple_yaml = Mock(return_value=config)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    addon.main()
                payload = json.loads(output.getvalue())
                self.assertEqual(payload["active_world"], expected["folder"])
                self.assertEqual(payload["active_world_id"], expected["id"])

    def test_player_templates_preserve_unknown(self):
        import jinja2
        import yaml
        env = jinja2.Environment()
        for folder in SENSOR_DIRS:
            package = yaml.safe_load((folder / "minecraft_package.yaml").read_text(encoding="utf-8"))
            sensors = package["template"][1]["sensor"]
            for key in ["players_online", "players_java", "players_bedrock"]:
                sensor = next(item for item in sensors if item["unique_id"] == "minecraft_" + key)
                for count in [None, 0, 3]:
                    args = {"state_attr": lambda *_: count}
                    self.assertEqual(env.from_string(sensor["availability"]).render(**args), str(count is not None))
                    if count is not None:
                        self.assertEqual(env.from_string(sensor["state"]).render(**args), str(count))


if __name__ == "__main__":
    unittest.main()

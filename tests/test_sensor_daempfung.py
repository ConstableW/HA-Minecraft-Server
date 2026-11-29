import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
YAMLS = [
    ROOT / "home-assistant" / "minecraft_package.yaml",
    ROOT / "minecraft-java/rootfs/usr/local/share/ha-minecraft/home-assistant/minecraft_package.yaml",
]
SENSORS = [p.with_name("minecraft_server_sensor.py") for p in YAMLS]
REMOVED = ["latency_ms", "latest_backup_mtime", "latest_backup_path", "log_count", "data_dir", "config_path", "host", "port", "protocol", "motd"]


def load(path):
    spec = importlib.util.spec_from_file_location("sensor_" + path.parent.parent.name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SensorDaempfungTests(unittest.TestCase):
    def test_yaml_attributes_removed_and_copies_identical(self):
        self.assertEqual(YAMLS[0].read_bytes(), YAMLS[1].read_bytes())
        self.assertEqual(SENSORS[0].read_bytes(), SENSORS[1].read_bytes())
        for path in YAMLS:
            package = yaml.safe_load(path.read_text(encoding="utf-8"))
            status = next(s["sensor"] for s in package["command_line"] if s["sensor"]["unique_id"] == "minecraft_server_status")
            for key in REMOVED:
                self.assertNotIn(key, status["json_attributes"])
            latency = next(s["sensor"] for s in package["command_line"] if s["sensor"]["unique_id"] == "minecraft_latency")
            self.assertIn("--latency", latency["command"])
            template_ids = [e["unique_id"] for t in package["template"] for e in t.get("sensor", [])]
            self.assertNotIn("minecraft_latency", template_ids)
            self.assertNotIn("state_class", path.read_text(encoding="utf-8"))

    def test_latency_rounded(self):
        for path in SENSORS:
            module = load(path)
            for raw, expected in [(0, 0), (4.9, 0), (5.1, 10), (14, 10), (26, 30)]:
                self.assertEqual(module.round_latency(raw), expected)

    def test_player_sample_sorted_without_player_model(self):
        for path in SENSORS:
            module = load(path)
            self.assertEqual(module.sorted_player_sample(["bob", "Alice", "carl"]), "Alice, bob, carl")
            module.player_model = None
            module.first_config = Mock(return_value=(None, {}))
            module.read_bedrock_status = Mock(return_value={})
            module.minecraft_status = Mock(return_value={"online": True, "player_sample": "zed, Bob, adam", "players_online": 3})
            import contextlib, io
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                module.main()
            self.assertEqual(json.loads(out.getvalue())["player_sample"], "adam, Bob, zed")


if __name__ == "__main__":
    unittest.main()

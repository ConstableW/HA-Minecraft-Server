#!/usr/bin/env python3
import importlib.util
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft" / "challenge_bridge.py"


def load_module():
    spec = importlib.util.spec_from_file_location("challenge_bridge", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = load_module()


class ChallengeBridgeTests(unittest.TestCase):
    def test_generates_tellraw_for_active_challenge_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            root = data / "challenges"
            root.mkdir()
            (root / "challenge-definitions.json").write_text(
                '{"challenges":[{"challenge_id":"weekly","status":"active","name":"Weekly","description":"Mine stuff","objectives":[{"id":"stone","name":"Stone","target":5}]}]}',
                encoding="utf-8",
            )
            (root / "player-profiles.json").write_text(
                '{"profiles":[{"profile_id":"profile_nacho","display_name":"NachoLoco","accounts":[{"name":"NachoLoco","uuid":"uuid-nacho"}]}]}',
                encoding="utf-8",
            )
            (root / "challenge-progress.json").write_text(
                '{"progress":{"weekly":{"profile_nacho":{"progress":{"stone":{"current":2,"target":5}}}}}}',
                encoding="utf-8",
            )
            commands = bridge.status_commands(data, "NachoLoco")
            self.assertGreaterEqual(len(commands), 2)
            self.assertTrue(commands[0].startswith("tellraw NachoLoco "))
            self.assertIn("Weekly", commands[0])
            self.assertIn("2/5", commands[1])

    def test_reads_new_challenge_command_log_lines_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "logs").mkdir()
            log = data / "logs" / "latest.log"
            state = data / "offset"
            log.write_text("[12:00:00 INFO]: NachoLoco issued server command: /challange\n", encoding="utf-8")
            first = bridge.read_new_log(data, state)
            second = bridge.read_new_log(data, state)
            self.assertIn("/challange", first)
            self.assertEqual(second, "")


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
import importlib.util
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft" / "permissions_manager.py"


def load_module():
    spec = importlib.util.spec_from_file_location("permissions_manager", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


permissions = load_module()


class PermissionsManagerTests(unittest.TestCase):
    def test_reads_luckperms_yaml_groups_and_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            groups = paths["groups_dir"]
            users = paths["users_dir"]
            groups.mkdir(parents=True)
            users.mkdir(parents=True)
            (groups / "trusted.yml").write_text(
                "name: trusted\npermissions:\n  - essentials.fly\n  - group.default\n  - prefix.100.&aTrusted\n",
                encoding="utf-8",
            )
            (users / "uuid-nacho.yml").write_text(
                "uuid: uuid-nacho\nusername: NachoLoco\npermissions:\n  - group.trusted\n",
                encoding="utf-8",
            )
            result = permissions.list_groups(paths)
            trusted = result[0]
            self.assertEqual(trusted["name"], "trusted")
            self.assertEqual(trusted["member_count"], 1)
            self.assertEqual(trusted["members"][0]["name"], "NachoLoco")
            self.assertEqual(trusted["permission_count"], 1)

    def test_blocks_critical_permission_for_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            with self.assertRaises(ValueError):
                permissions.set_group_permission(paths, {}, lambda _o, _c: {"sent": True}, "default", "minecraft.command.op")
            audit = permissions.read_audit(paths)
            self.assertEqual(audit[0]["result"], "blocked")

    def test_profile_group_syncs_to_all_accounts_and_audits(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            commands = []

            def runner(_options, command):
                commands.append(command)
                return {"sent": True, "command": command}

            profile = {
                "profile_id": "profile_steve",
                "accounts": [
                    {"platform": "java", "uuid": "java-uuid", "name": "Steve123"},
                    {"platform": "bedrock", "uuid": "bedrock-uuid", "name": ".BedrockSpieler"},
                ],
            }
            result = permissions.add_profile_to_group(paths, {}, runner, profile, "trusted")
            self.assertEqual(result["status"], "synced")
            self.assertEqual(len(commands), 2)
            self.assertIn("lp user java-uuid parent add trusted", commands)
            self.assertIn("lp user bedrock-uuid parent add trusted", commands)
            overview = permissions.overview(paths, [profile])
            self.assertEqual(overview["profiles"][0]["sync_status"], "ok")
            self.assertTrue(permissions.read_audit(paths))

    def test_rotate_exclusive_winner_grants_winner_and_temporary_fly(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            commands = []

            def runner(_options, command):
                commands.append(command)
                return {"sent": True, "command": command}

            old = {"profile_id": "profile_old", "accounts": [{"uuid": "old-uuid", "name": "Old"}]}
            new = {"profile_id": "profile_new", "accounts": [{"uuid": "new-uuid", "name": "New"}]}
            permissions.add_profile_to_group(paths, {}, runner, old, "challenge_winner")
            permissions.rotate_exclusive_winner(paths, {}, runner, [old, new], "profile_new")
            self.assertIn("lp user old-uuid parent remove challenge_winner", commands)
            self.assertIn("lp user new-uuid parent add challenge_winner", commands)
            self.assertIn("lp user new-uuid parent addtemp challenge_fly 7d", commands)

    def test_prepares_luckperms_yaml_storage_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            result = permissions.ensure_yaml_storage_config(paths)
            self.assertTrue(result["changed"])
            self.assertEqual(result["status"], "created")
            self.assertIn("storage-method: yaml", (paths["luckperms"] / "config.yml").read_text(encoding="utf-8"))

    def test_can_force_existing_luckperms_storage_to_yaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            paths["luckperms"].mkdir(parents=True)
            config = paths["luckperms"] / "config.yml"
            config.write_text("storage-method: h2\n", encoding="utf-8")
            guarded = permissions.ensure_yaml_storage_config(paths)
            self.assertEqual(guarded["status"], "existing_non_yaml")
            forced = permissions.ensure_yaml_storage_config(paths, force=True)
            self.assertEqual(forced["status"], "changed_to_yaml")
            self.assertIn("storage-method: yaml", config.read_text(encoding="utf-8"))

    def test_assigns_command_permission_to_multiple_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            commands = []

            def runner(_options, command):
                commands.append(command)
                return {"sent": True, "command": command}

            result = permissions.set_permission_for_groups(paths, {}, runner, "default, builder", "spu.command.afk")
            self.assertEqual(len(result), 2)
            self.assertIn("lp group default permission set spu.command.afk true", commands)
            self.assertIn("lp group builder permission set spu.command.afk true", commands)

    def test_disables_luckperms_log_notify(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = permissions.data_paths(tmp)
            paths["luckperms"].mkdir(parents=True)
            config = paths["luckperms"] / "config.yml"
            config.write_text("storage-method: yaml\nlog-notify: true\n", encoding="utf-8")
            result = permissions.ensure_log_notify_disabled(paths)
            self.assertTrue(result["changed"])
            self.assertIn("log-notify: false", config.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

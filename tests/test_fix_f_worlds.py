#!/usr/bin/env python3
"""World regressions; fixtures remain in .hasec-tmp for HASEC cleanup."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
CONTROLLER = ROOT / "minecraft-java/rootfs/usr/local/bin/ha-minecraft"
sys.path.insert(0, str(LIB))


def load(name):
    spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


manager = load("world_manager")
browser = load("plugin_browser")


class WorldTests(unittest.TestCase):
    def setUp(self):
        base = ROOT / ".hasec-tmp"
        base.mkdir(exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="fix-f-", dir=base))
        self.media = self.tmp / "media"
        self.runtime = self.tmp / "runtime"
        self.media.mkdir()
        self.runtime.mkdir()
        self.options = {"active_world": "old", "level_name": "old", "worlds": [
            {"id": name, "folder": name} for name in ("old", "other")
        ]}
        for name in ("old", "other"):
            self.world(self.media, name)
        self.env = patch.dict(os.environ, {
            "RUNTIME_DATA_DIR": str(self.runtime),
            "MINECRAFT_CONTROL_STATE_FILE": str(self.tmp / "state"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def world(self, root, name, value=b"world"):
        path = root / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "level.dat").write_bytes(value)
        return path

    def running(self, folder="other", server_type="PAPER"):
        (self.media / ".runtime-world.json").write_text(json.dumps({
            "folder": folder, "server_type": server_type,
        }), encoding="utf-8")

    def shell(self, body, names=()):
        source = CONTROLLER.read_text(encoding="utf-8")
        functions = []
        for name in names:
            match = re.search(rf"^{name}\(\) \{{\n.*?^\}}", source, re.M | re.S)
            self.assertIsNotNone(match, name)
            functions.append(match.group())
        # cwd-relative paths also work with Windows Python called from Git Bash.
        script = f'''set -Eeuo pipefail
source "{LIB.as_posix()}/common.sh"
MC_DATA_DIR=media RUNTIME_DATA_DIR=runtime BACKUP_DIR=media/backups
LIB_DIR="{LIB.as_posix()}"
PERSISTENT_OPTIONS_YAML=options.yaml
log() {{ :; }}
''' + "\n".join(functions) + "\n" + body
        result = subprocess.run([os.environ.get("HA_TEST_BASH", "bash"), "-c", script],
                                cwd=self.tmp, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_rejected_immediate_activation_keeps_active_world(self):
        handler = object.__new__(browser.PluginBrowser)
        handler.is_admin = Mock(return_value=True)
        handler.render_index = Mock()
        saved = []
        with patch.multiple(browser, DATA_DIR=self.media,
                            WORLD_ACTION_LOCK=self.tmp / "ui.lock",
                            load_options=Mock(return_value=self.options),
                            parse_urlencoded_form=Mock(return_value={"folder": "new", "activate": "true"}),
                            load_world_manager_module=Mock(return_value=manager),
                            write_options=Mock(side_effect=lambda value: saved.append(json.loads(json.dumps(value)))),
                            clear_autorefresh_disabled=Mock(), write_control_state=Mock(),
                            write_pending_slot=Mock(), enqueue_command=Mock()):
            handler.world_action("create")
        self.assertEqual(saved[-1]["active_world"], "old")
        manager.write_options(self.tmp / "options.yaml", saved[-1])
        self.shell('''
load_options() { :; }
disruptive_action_allowed() { return 1; }
switch_world new
''', self.switch_functions())
        self.assertEqual(manager.read_options(self.tmp / "options.yaml")["active_world"], "old")

    @staticmethod
    def switch_functions():
        # Include new helper when present; baseline tests still exercise the old code.
        source = CONTROLLER.read_text(encoding="utf-8")
        return [name for name in ("switch_world", "switch_world_locked") if f"{name}() {{" in source]

    def test_switch_stops_before_committing_target_and_checks_guard_once(self):
        manager.write_options(self.tmp / "options.yaml", self.options)
        self.shell('''
load_options() { BACKUP_ON_WORLD_SWITCH=FALSE; }
CHECKS=0
disruptive_action_allowed() { CHECKS=$((CHECKS + 1)); [[ "$CHECKS" == 1 ]]; }
stop_server() {
  python3 -c 'import yaml; assert yaml.safe_load(open("options.yaml"))["active_world"] == "old"'
  echo stopped > stopped
}
start_server() { test -f stopped; }
switch_world other
test "$CHECKS" = 1
test -f stopped
''', self.switch_functions() + ["restart_server"])
        self.assertEqual(manager.read_options(self.tmp / "options.yaml")["active_world"], "other")

    def test_running_world_cannot_be_deleted_with_stale_options(self):
        self.running()
        with self.assertRaisesRegex(RuntimeError, "[Ll]aufende|[Rr]unning"):
            manager.delete_to_trash(self.options, self.media, "other")
        self.assertTrue((self.media / "other/level.dat").exists())

    def test_activation_request_releases_lock_before_controller_can_consume(self):
        handler = object.__new__(browser.PluginBrowser)
        handler.is_admin = Mock(return_value=True)
        handler.render_index = Mock()

        def enqueue(*args, **kwargs):
            self.assertTrue(manager.acquire_operation_lock(self.media))
            manager.release_operation_lock(self.media)

        for action, form in (("activate", {}), ("create", {"folder": "new", "activate": "true"})):
            with self.subTest(action=action), patch.multiple(
                browser, DATA_DIR=self.media, load_options=Mock(return_value=self.options),
                parse_urlencoded_form=Mock(return_value=form),
                load_world_manager_module=Mock(return_value=manager),
                write_options=Mock(), clear_autorefresh_disabled=Mock(),
                write_control_state=Mock(), write_pending_slot=Mock(),
                enqueue_command=Mock(side_effect=enqueue),
            ):
                handler.world_action(action, "other")
                browser.enqueue_command.assert_called_once()
                self.assertNotIn("fehlgeschlagen", handler.render_index.call_args.args[0])

    def test_shared_lock_blocks_controller_and_ui_file_actions(self):
        self.assertTrue(manager.acquire_operation_lock(self.media))
        self.assertFalse(manager.acquire_operation_lock(self.media))
        self.shell('''
load_options() { echo touched > touched; }
switch_world other
test ! -f touched
''', self.switch_functions())
        handler = object.__new__(browser.PluginBrowser)
        handler.is_admin = Mock(return_value=True)
        handler.render_index = Mock()
        with patch.multiple(browser, DATA_DIR=self.media,
                            load_options=Mock(return_value=self.options),
                            parse_urlencoded_form=Mock(return_value={}),
                            load_world_manager_module=Mock(return_value=manager)):
            handler.world_action("delete", "other")
        self.assertTrue((self.media / "other/level.dat").exists())
        self.assertIn("laeuft bereits", handler.render_index.call_args.args[0])
        manager.release_operation_lock(self.media)

    def test_upgrade_fallback_protects_level_name(self):
        (self.media / "server.properties").write_text("level-name=other\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Laufende"):
            manager.delete_to_trash(self.options, self.media, "other")

    def test_partial_trash_failure_restores_world_parts(self):
        self.world(self.media, "other_nether")
        self.world(self.runtime, "other")
        original = manager.shutil.move
        def move(source, target):
            if Path(source) == self.media / "other_nether":
                raise OSError("move failed")
            return original(source, target)
        with patch.object(manager.shutil, "move", side_effect=move):
            with self.assertRaisesRegex(OSError, "move failed"):
                manager.delete_to_trash(self.options, self.media, "other")
        for path in (self.media / "other", self.media / "other_nether", self.runtime / "other"):
            self.assertTrue((path / "level.dat").exists(), path)
        self.assertIsNotNone(manager.find_world(self.options, self.media, "other"))

    def test_paper_runtime_alias_moves_link_without_traversing(self):
        alias = self.runtime / "other"
        original_resolve = Path.resolve
        original_is_symlink = Path.is_symlink
        moved = []
        with patch.object(Path, "resolve", autospec=True,
                          side_effect=lambda p: self.media / "other" if p == alias else original_resolve(p)), \
             patch.object(Path, "is_symlink", autospec=True,
                          side_effect=lambda p: p == alias or original_is_symlink(p)), \
             patch.object(manager.shutil, "move", side_effect=lambda source, dest: moved.append(Path(source))):
            manager.delete_to_trash(self.options, self.media, "other")
        self.assertEqual(moved, [self.media / "other", alias])

    def test_trash_moves_dimensions_and_runtime_and_prevents_resurrection(self):
        for root in (self.media, self.runtime):
            for suffix in ("", "_nether", "_the_end"):
                self.world(root, "other" + suffix)
        manager.delete_to_trash(self.options, self.media, "other")
        for root in (self.media, self.runtime):
            for suffix in ("", "_nether", "_the_end"):
                self.assertFalse((root / ("other" + suffix)).exists())
        self.assertEqual(len(list((self.media / "trash/worlds").rglob("level.dat"))), 6)
        manager.create_world(self.options, self.media, "other")
        # Even a leftover/reintroduced old runtime copy must be invalidated.
        self.world(self.runtime, "other", b"stale")
        self.shell('''
validate_world_selection other TRUE
test ! -f media/other/level.dat
sync_world_from_media other
test ! -f runtime/other/level.dat
runtime_world_is_current other
''')

    def test_export_contains_all_dimensions(self):
        self.world(self.media, "other_nether")
        self.world(self.media, "other_the_end")
        self.world(self.media / "other", "DIM1")
        result = manager.export_world(self.options, self.media, "other")
        with tarfile.open(result["path"]) as archive:
            self.assertTrue({"other/level.dat", "other_nether/level.dat",
                             "other_the_end/level.dat", "other/DIM1/level.dat"}.issubset(archive.getnames()))

    def test_live_export_freezes_saves_and_uses_vanilla_runtime(self):
        self.running(server_type="VANILLA")
        self.world(self.runtime, "other", b"current")
        self.world(self.runtime, "other_nether", b"current-nether")
        commands = []
        result = manager.export_world(self.options, self.media, "other",
                                      rcon=lambda opts, cmd: commands.append(cmd))
        self.assertEqual(commands, ["save-off", "save-all flush", "save-on"])
        with tarfile.open(result["path"]) as archive:
            self.assertEqual(archive.extractfile("other/level.dat").read(), b"current")
            self.assertEqual(archive.extractfile("other_nether/level.dat").read(), b"current-nether")

    def test_live_export_rejects_rcon_failure_and_always_resumes(self):
        self.running()
        for failure in ("save-off", "save-all flush", "save-on"):
            commands = []

            def rcon(opts, cmd):
                commands.append(cmd)
                if cmd == failure:
                    raise RuntimeError("RCON failed")

            with self.subTest(failure=failure), self.assertRaisesRegex(RuntimeError, "RCON"):
                manager.export_world(self.options, self.media, "other", rcon=rcon)
            self.assertEqual(commands[-1], "save-on")
            self.assertFalse(list(self.media.glob("world-exports/*.tar.gz")))
        with self.assertRaisesRegex(RuntimeError, "RCON"):
            manager.export_world(self.options, self.media, "other")

    def test_interrupted_export_has_no_partial_archive_and_resumes(self):
        self.running()
        commands = []
        with patch.object(tarfile.TarFile, "add", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                manager.export_world(self.options, self.media, "other",
                                     rcon=lambda opts, cmd: commands.append(cmd))
        self.assertEqual(commands, ["save-off", "save-all flush", "save-on"])
        self.assertEqual(list((self.media / "world-exports").iterdir()), [])

    def test_world_switch_backup_ignores_shutdown_setting_and_cooldown(self):
        manager.write_options(self.tmp / "options.yaml", self.options)
        self.shell(f'''
source "{LIB.as_posix()}/backup.sh"
server_is_running() {{ return 1; }}
fix_media_permissions() {{ :; }}
load_options() {{ BACKUP_ON_SHUTDOWN=FALSE; BACKUP_ON_WORLD_SWITCH=TRUE; }}
disruptive_action_allowed() {{ return 0; }}
stop_server() {{ echo stopped > stopped; }}
start_server() {{ test -f stopped; }}
BACKUP_MIN_INTERVAL_MINUTES=30 BACKUP_RETENTION_DAYS=0 BACKUP_KEEP_LAST=0
mkdir -p "$BACKUP_DIR"
date +%s > "$BACKUP_DIR/.last-successful-backup"
switch_world other
test -n "$(find "$BACKUP_DIR" -name 'minecraft-*.world-switch.tar.gz')"
''', self.switch_functions() + ["restart_server"])

    def test_failed_switch_backup_keeps_original_selection(self):
        manager.write_options(self.tmp / "options.yaml", self.options)
        self.shell('''
load_options() { BACKUP_ON_SHUTDOWN=FALSE; BACKUP_ON_WORLD_SWITCH=TRUE; }
disruptive_action_allowed() { return 0; }
stop_server() { :; }
start_server() { echo started > started; }
create_backup() { return 1; }
switch_world other
test ! -f started
''', self.switch_functions() + ["restart_server"])
        self.assertEqual(manager.read_options(self.tmp / "options.yaml")["active_world"], "old")

    def test_resolved_path_outside_root_is_rejected_even_without_symlinks(self):
        with self.assertRaisesRegex(RuntimeError, "[Pp]ath|[Pp]fad"):
            manager.world_dir(self.media, "../runtime")
        original = Path.resolve
        with patch.object(Path, "resolve", autospec=True,
                          side_effect=lambda p: self.runtime if p.name == "escape" else original(p)):
            with self.assertRaises(RuntimeError):
                manager.world_dir(self.media, "escape")

    def test_mock_symlink_rejected_for_activation_delete_and_export_target(self):
        original = Path.is_symlink
        for name, operation in (
            ("other", lambda: manager.activate_world(self.options, self.media, "other")),
            ("other", lambda: manager.delete_to_trash(self.options, self.media, "other")),
            ("world-exports", lambda: manager.export_world(self.options, self.media, "other")),
        ):
            with self.subTest(name=name), patch.object(Path, "is_symlink", autospec=True,
                    side_effect=lambda p: p.name == name or original(p)):
                with self.assertRaisesRegex(RuntimeError, "[Ss]ymlink"):
                    operation()

    def test_real_external_symlink_is_rejected(self):
        try:
            (self.media / "escape").symlink_to(self.runtime, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Symlinks unavailable: {exc}")
        with self.assertRaises(RuntimeError):
            manager.world_dir(self.media, "escape")


if __name__ == "__main__":
    unittest.main()

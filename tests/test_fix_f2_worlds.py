#!/usr/bin/env python3
"""Fix F2 regressions. Fixtures remain in .hasec-tmp for HASEC."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fix_f_worlds as fix_f
from test_fix_f_worlds import manager, browser, LIB, CONTROLLER


class ProcessDeath(BaseException):
    pass


class F2Tests(unittest.TestCase):
    world = fix_f.WorldTests.world
    running = fix_f.WorldTests.running
    shell = fix_f.WorldTests.shell

    def setUp(self):
        fix_f.WorldTests.setUp(self)
        self.pending = self.tmp / "pending"
        self.queue = self.tmp / "commands"
        self.queue.mkdir()
        self.extra_env = patch.dict(os.environ, {
            "MINECRAFT_PENDING_SLOT_FILE": str(self.pending),
            "MINECRAFT_COMMAND_DIR": str(self.queue),
        })
        self.extra_env.start()
        self.addCleanup(self.extra_env.stop)

    def test_dimensions_protected_in_both_directions(self):
        for protection in ("active", "running", "pending", "queued", "reserved"):
            for suffix in ("_nether", "_the_end"):
                for reverse in (False, True):
                    with self.subTest(protection=protection, suffix=suffix, reverse=reverse):
                        base = f"{protection}-{suffix}-{reverse}".lower()
                        protected, deleted = (base + suffix, base) if reverse else (base, base + suffix)
                        self.world(self.media, protected)
                        self.world(self.media, deleted)
                        opts = {"active_world": "old", "level_name": "old", "worlds": [
                            {"id": name, "folder": name} for name in ("old", protected, deleted)]}
                        self.running(protected if protection == "running" else "old")
                        self.pending.write_text(protected if protection == "pending" else "")
                        (self.queue / "target.json").write_text(json.dumps({
                            "action": "world.activate", "slot": protected if protection == "queued" else "old"}))
                        if protection == "active":
                            opts["active_world"] = protected
                        if protection == "reserved":
                            manager.reserve_activation(protected)
                        with self.assertRaisesRegex(RuntimeError, "[Ww]orld|Welt"):
                            manager.delete_to_trash(opts, self.media, deleted)
                        self.assertTrue((self.media / protected / "level.dat").exists())
                        self.assertTrue((self.media / deleted / "level.dat").exists())

    def test_registration_rejects_dimension_collisions_both_directions(self):
        for existing, new in (("old", "old_nether"), ("fresh_the_end", "fresh")):
            with self.subTest(existing=existing):
                opts = {"active_world": existing, "worlds": [{"id": existing, "folder": existing}]}
                self.world(self.media, existing)
                with self.assertRaisesRegex(RuntimeError, "[Cc]oll|[Kk]oll|[Dd]imension"):
                    manager.create_world(opts, self.media, new)

    def test_resolve_rejects_internal_and_external_symlinks_in_all_parts(self):
        original_resolve, original_link = Path.resolve, Path.is_symlink
        for external in (False, True):
            for suffix in ("", "_nether", "_the_end"):
                candidate = self.media / ("old" + suffix)
                target = self.runtime if external else self.media / "other"
                with self.subTest(external=external, suffix=suffix), \
                        patch.object(Path, "is_symlink", autospec=True,
                                     side_effect=lambda p: p == candidate or original_link(p)), \
                        patch.object(Path, "resolve", autospec=True,
                                     side_effect=lambda p: target if p == candidate else original_resolve(p)):
                    with self.assertRaises(RuntimeError):
                        manager.resolve(self.options, self.media)

    def interrupt_delete(self, step):
        for root in (self.media, self.runtime):
            for suffix in ("", "_nether", "_the_end"):
                self.world(root, "other" + suffix, (root.name + suffix).encode())
        original = manager.shutil.move
        calls = 0

        def move(source, target):
            nonlocal calls
            result = original(source, target)
            calls += 1
            if calls == step:
                raise ProcessDeath()
            return result

        with patch.object(manager.shutil, "move", side_effect=move), self.assertRaises(ProcessDeath):
            manager.delete_to_trash(self.options, self.media, "other")

    def test_process_death_after_every_move_recovers_before_next_action(self):
        for step in range(1, 7):
            with self.subTest(step=step):
                self.interrupt_delete(step)
                with self.assertRaisesRegex(RuntimeError, "Transaktion"):
                    manager.activate_world(self.options, self.media, "other")
                with self.assertRaisesRegex(RuntimeError, "Transaktion"):
                    manager.create_world(self.options, self.media, "other")
                # New owner gets the lock, then replays the persisted plan.
                self.assertTrue(manager.acquire_operation_lock(self.media))
                manager.release_operation_lock(self.media)
                for root in (self.media, self.runtime):
                    for suffix in ("", "_nether", "_the_end"):
                        self.assertEqual((root / ("other" + suffix) / "level.dat").read_bytes(),
                                         (root.name + suffix).encode())
                self.assertFalse(manager.trash_journal().exists())
                self.assertIsNotNone(manager.find_world(self.options, self.media, "other"))

    def test_failed_recovery_blocks_actions_and_preserves_both_copies(self):
        self.interrupt_delete(1)
        self.world(self.media, "other", b"new-conflicting-data")
        with self.assertRaisesRegex(RuntimeError, "trash.*worlds"):
            manager.acquire_operation_lock(self.media)
        self.assertTrue(manager.trash_journal().exists())
        self.assertFalse((self.runtime / ".ha-world-operation-lock").exists())
        with self.assertRaisesRegex(RuntimeError, "Transaktion"):
            manager.activate_world(self.options, self.media, "other")
        self.assertEqual((self.media / "other/level.dat").read_bytes(), b"new-conflicting-data")
        self.assertTrue(list((self.media / "trash/worlds").glob("*/media/other/level.dat")))

    def test_pending_target_is_protected_during_enqueue_gap(self):
        handler = object.__new__(browser.PluginBrowser)
        handler.is_admin = Mock(return_value=True)
        handler.render_index = Mock()

        def enqueue(*args, **kwargs):
            self.assertTrue(manager.acquire_operation_lock(self.media))
            try:
                with self.assertRaisesRegex(RuntimeError, "Vorgemerkte"):
                    manager.delete_to_trash(self.options, self.media, "other")
            finally:
                manager.release_operation_lock(self.media)

        with patch.multiple(browser, DATA_DIR=self.media, PENDING_SLOT_FILE=self.pending,
                            load_options=Mock(return_value=self.options),
                            parse_urlencoded_form=Mock(return_value={}),
                            load_world_manager_module=Mock(return_value=manager),
                            clear_autorefresh_disabled=Mock(), write_control_state=Mock(),
                            enqueue_command=Mock(side_effect=enqueue)):
            handler.world_action("activate", "other")
            browser.enqueue_command.assert_called_once()
        self.assertNotIn("fehlgeschlagen", handler.render_index.call_args.args[0])

    def test_competing_activation_keeps_first_target_protected_until_queued(self):
        for action in ("activate", "create", "legacy-start", "legacy-world", "legacy-world_slot"):
            with self.subTest(action=action):
                first = {"activate": "other", "create": "new"}.get(action, action)
                second = "next-" + action
                self.world(self.media, second)
                if action.startswith("legacy-"):
                    self.world(self.media, first)
                    self.options["worlds"].append({"id": first, "folder": first})
                self.world(self.media, first + "_nether")
                self.options["worlds"].extend([
                    {"id": second, "folder": second},
                    {"id": first + "_nether", "folder": first + "_nether"},
                ] if action == "activate" else [{"id": second, "folder": second}])
                handler = object.__new__(browser.PluginBrowser)
                handler.is_admin = Mock(return_value=True)
                handler.render_index = Mock()
                handler.redirect_home = Mock()
                original_enqueue = browser.enqueue_command
                attempts = []

                def enqueue(command, **payload):
                    if payload["slot"] == first:
                        # A released the lock; B overwrites the singleton pending
                        # slot and publishes its own command before A can publish.
                        with patch.object(browser, "parse_urlencoded_form", return_value={}):
                            handler.world_action("activate", second)
                        self.assertEqual(self.pending.read_text().strip(), second)
                        self.assertTrue(manager.acquire_operation_lock(self.media))
                        try:
                            candidates = [first]
                            if action == "activate":
                                candidates.append(first + "_nether")
                            for candidate in candidates:
                                try:
                                    manager.delete_to_trash(self.options, self.media, candidate)
                                except RuntimeError as exc:
                                    attempts.append((candidate, str(exc)))
                                else:
                                    attempts.append((candidate, "UNPROTECTED"))
                        finally:
                            manager.release_operation_lock(self.media)
                    original_enqueue(command, **payload)

                form = {} if action == "activate" else {"folder": first, "activate": "true"}
                with patch.multiple(browser, DATA_DIR=self.media, COMMAND_DIR=self.queue,
                                    PENDING_SLOT_FILE=self.pending,
                                    load_options=Mock(return_value=self.options),
                                    parse_urlencoded_form=Mock(return_value=form),
                                    load_world_manager_module=Mock(return_value=manager),
                                    write_options=Mock(), clear_autorefresh_disabled=Mock(),
                                    write_control_state=Mock(), enqueue_command=Mock(side_effect=enqueue)):
                    if action.startswith("legacy-"):
                        handler.handle_command(action.removeprefix("legacy-"), first)
                    else:
                        handler.world_action(action, first)
                self.assertEqual(len(attempts), 2 if action == "activate" else 1)
                for candidate, outcome in attempts:
                    self.assertIn("Vorgemerkte", outcome, candidate)
                queued = {json.loads(path.read_text())["slot"] for path in self.queue.glob("*.json")}
                self.assertTrue({first, second} <= queued)
                self.assertFalse(list(self.runtime.glob(".ha-world-activation-*.json")))
                self.assertNotIn("fehlgeschlagen", handler.render_index.call_args.args[0])

    def test_activation_queue_does_not_overwrite_same_millisecond_requests(self):
        with patch.object(browser, "COMMAND_DIR", self.queue), patch.object(browser.time, "time", return_value=123):
            browser.enqueue_command("world.activate", slot="other")
            browser.enqueue_command("world.activate", slot="old")
        self.assertEqual(sorted(json.loads(p.read_text())["slot"] for p in self.queue.glob("*.json")),
                         ["old", "other"])

    def test_failed_enqueue_releases_reservation_and_world_lock(self):
        handler = object.__new__(browser.PluginBrowser)
        handler.is_admin = Mock(return_value=True)
        handler.render_index = Mock()
        for action in ("activate", "create", "legacy-start", "legacy-world", "legacy-world_slot"):
            form = {} if action == "activate" else {"folder": "new", "activate": "true"}
            with self.subTest(action=action), patch.multiple(
                browser, DATA_DIR=self.media, PENDING_SLOT_FILE=self.pending,
                load_options=Mock(return_value=self.options),
                parse_urlencoded_form=Mock(return_value=form),
                load_world_manager_module=Mock(return_value=manager), write_options=Mock(),
                clear_autorefresh_disabled=Mock(), write_control_state=Mock(),
                enqueue_command=Mock(side_effect=OSError("queue unavailable")),
            ):
                if action.startswith("legacy-"):
                    handler.handle_command(action.removeprefix("legacy-"), "other")
                else:
                    handler.world_action(action, "other")
                self.assertIn("queue unavailable", handler.render_index.call_args.args[0])
                self.assertFalse(list(self.runtime.glob(".ha-world-activation-*.json")))
                self.assertTrue(manager.acquire_operation_lock(self.media))
                manager.release_operation_lock(self.media)

    def test_abandoned_activation_reservation_is_not_broken(self):
        self.assertTrue(manager.acquire_operation_lock(self.media))
        reservation = manager.reserve_activation("other")
        manager.release_operation_lock(self.media)
        self.pending.write_text("old")
        # Simulate a handler that died after releasing the lock, before enqueue.
        self.assertTrue(manager.acquire_operation_lock(self.media))
        try:
            with self.assertRaisesRegex(RuntimeError, "Vorgemerkte"):
                manager.delete_to_trash(self.options, self.media, "other")
            self.assertTrue(reservation.is_file())
        finally:
            manager.release_operation_lock(self.media)

    def test_normal_autostart_and_restart_reject_symlinks_before_launch(self):
        manager.write_options(self.tmp / "options.yaml", self.options)
        # Windows hosts may lack symlink privileges. Emulate only OS path queries
        # in the actual Python CLI, leaving controller/error propagation intact.
        shim = self.tmp / "symlink_cli.py"
        shim.write_text('''import os, runpy, sys
from pathlib import Path
original_resolve, original_link = Path.resolve, Path.is_symlink
candidate = Path.cwd() / "media" / ("old" + os.environ["F2_SUFFIX"])
target = Path.cwd() / ("runtime" if os.environ["F2_EXTERNAL"] == "1" else "media/other")
Path.resolve = lambda p: target if p == candidate else original_resolve(p)
Path.is_symlink = lambda p: p == candidate or original_link(p)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
''', encoding="utf-8")
        for mode in ("normal", "auto", "restart"):
            for external in (False, True):
                for suffix in ("", "_nether", "_the_end"):
                    with self.subTest(mode=mode, external=external, suffix=suffix):
                        self.shell(f'''
export F2_SUFFIX='{suffix}' F2_EXTERNAL='{int(external)}'
python3() {{ command python "{shim.as_posix()}" "$@"; }}
log() {{ printf '%s\n' "$2" >&2; }}
server_is_running() {{ return 1; }}
set_control_state() {{ :; }}
load_options() {{ EULA=TRUE MEMORY_INITIAL=1G MEMORY_MAX=2G ENABLE_RCON=FALSE RCON_PASSWORD=''; }}
prepare_data_dir() {{ :; }}
run_migration() {{ :; }}
stop_server() {{ :; }}
disruptive_action_allowed() {{ return 0; }}
maybe_backup_before_paper_world_migration() {{ echo UNEXPECTED_LAUNCH; return 1; }}
attempt() {{
  case '{mode}' in
    normal) start_server ;;
    auto) SERVER_AUTOSTART=TRUE; if [[ "$SERVER_AUTOSTART" == TRUE ]]; then start_server; fi ;;
    restart) restart_server manual ;;
  esac
}}
if attempt > start.out 2> start.err; then exit 10; fi
! grep -q UNEXPECTED_LAUNCH start.out
grep -Eiq 'symlink|outside data' start.err
test ! -d runtime/.ha-world-operation-lock
''', ["start_server", "start_server_locked", "restart_server", "configure_server_environment",
      "load_active_world_runtime", "resolve_active_world_json"])

    def test_start_recovers_journal_under_lock(self):
        self.interrupt_delete(3)
        self.shell('''
start_server_locked() {
  test -d runtime/.ha-world-operation-lock
  test ! -e runtime/.ha-world-trash-journal.json
  test -f media/other/level.dat
  test -f media/other_nether/level.dat
  test -f media/other_the_end/level.dat
  python3 -c 'import os; assert not os.environ.get("HA_WORLD_OPERATION_LOCK_HELD")'
}
start_server
test ! -d runtime/.ha-world-operation-lock
''', ["start_server"])

    def test_stale_world_lock_blocks_recovery_until_explicit_release(self):
        self.assertTrue(manager.acquire_operation_lock(self.media))
        self.interrupt_delete(2)
        self.assertFalse(manager.acquire_operation_lock(self.media))
        self.assertTrue(manager.trash_journal().exists())
        self.shell('''
start_server_locked() { echo unsafe > launched; }
if start_server; then exit 9; fi
test ! -e launched
test -e runtime/.ha-world-trash-journal.json
''', ["start_server"])
        # An inspected stale owner is explicitly released; no age-based stealing.
        manager.release_operation_lock(self.media)
        self.assertTrue(manager.acquire_operation_lock(self.media))
        manager.release_operation_lock(self.media)
        self.assertTrue((self.media / "other/level.dat").exists())

    def test_controller_keeps_queued_target_until_switch_has_lock(self):
        (self.queue / "target.json").write_text(json.dumps({"action": "world.activate", "slot": "other"}))
        self.shell('''
COMMAND_DIR=commands
switch_world() {
  test -f commands/target.json
  mkdir runtime/.ha-world-operation-lock
  test -f commands/target.json
  rmdir runtime/.ha-world-operation-lock
}
process_controller_commands
test ! -e commands/target.json
''', ["process_controller_commands"])

    def test_background_loops_do_not_inherit_world_lock_ownership(self):
        self.shell('''
ENABLE_AUTO_BACKUP=TRUE ENABLE_AUTOPAUSE=FALSE SERVER_TYPE=VANILLA
backup_loop() {
  test "${HA_WORLD_OPERATION_LOCK_HELD:-}" != 1
  if world_manager_command recover --options-file options.yaml --data-dir media; then exit 9; fi
}
launch_loops() { start_support_loops; wait "$BACKUP_LOOP_PID"; }
with_world_operation_lock launch_loops
test ! -d runtime/.ha-world-operation-lock
''', ["start_support_loops"])

    def test_world_lock_released_when_configuration_exits_shell(self):
        self.shell('''
bad_configuration() { fail "invalid configuration"; }
if ( with_world_operation_lock bad_configuration ); then exit 9; fi
test ! -d runtime/.ha-world-operation-lock
with_world_operation_lock true
test ! -d runtime/.ha-world-operation-lock
''')

    def backup_script(self, pause=False, expect_busy=False):
        # stdin is a barrier when tar begins reading; no timing-based race test.
        pause_command = 'echo READING; read -r release' if pause else ':'
        call = 'if create_backup parallel true; then exit 9; fi' if expect_busy else 'create_backup parallel true'
        return f'''set -Eeuo pipefail
source "{LIB.as_posix()}/backup.sh"
MC_DATA_DIR=media RUNTIME_DATA_DIR=runtime BACKUP_DIR=media/backups
BACKUP_MIN_INTERVAL_MINUTES=0 BACKUP_KEEP_LAST=0 BACKUP_RETENTION_DAYS=0
ENABLE_RCON=TRUE RCON_MESSAGE_BACKUP_SAVE=TRUE RCON_PASSWORD=test
server_is_running() {{ return 0; }}
log() {{ :; }}
rcon_cmd() {{ printf 'backup:%s\n' "$1" >> rcon.log; }}
tar() {{
  echo backup:read-start >> rcon.log
  {pause_command}
  command tar "$@"
  echo backup:read-end >> rcon.log
}}
{call}
'''

    def rcon(self, options, command):
        with (self.tmp / "rcon.log").open("a", encoding="utf-8") as handle:
            handle.write("export:" + command + "\n")

    def run_backup(self, expect_busy=False):
        result = subprocess.run([os.environ.get("HA_TEST_BASH", "bash"), "-c",
                                 self.backup_script(expect_busy=expect_busy)], cwd=self.tmp,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_export_holds_backup_lock_through_read_and_save_on(self):
        self.running()
        reading, release = threading.Event(), threading.Event()
        errors = []
        original = manager.tarfile.TarFile.add

        def add(archive, *args, **kwargs):
            reading.set()
            if not release.wait(10):
                raise RuntimeError("test barrier timed out")
            return original(archive, *args, **kwargs)

        def export():
            try:
                manager.export_world(self.options, self.media, "other", rcon=self.rcon)
            except BaseException as exc:
                errors.append(exc)

        with patch.object(manager.tarfile.TarFile, "add", add):
            thread = threading.Thread(target=export)
            thread.start()
            try:
                self.assertTrue(reading.wait(10))
                self.run_backup(expect_busy=True)
                self.assertEqual((self.tmp / "rcon.log").read_text().splitlines(),
                                 ["export:save-off", "export:save-all flush"])
            finally:
                release.set()
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.run_backup()
        self.assertEqual((self.tmp / "rcon.log").read_text().splitlines(), [
            "export:save-off", "export:save-all flush", "export:save-on",
            "backup:save-off", "backup:save-all flush", "backup:read-start",
            "backup:read-end", "backup:save-on"])

    def test_backup_holds_export_lock_through_read_and_save_on(self):
        self.running()
        process = subprocess.Popen([os.environ.get("HA_TEST_BASH", "bash"), "-c",
                                    self.backup_script(pause=True)], cwd=self.tmp,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(process.stdout.readline().strip(), "READING")
            with self.assertRaisesRegex(RuntimeError, "Sperre"):
                manager.export_world(self.options, self.media, "other", rcon=self.rcon)
            self.assertEqual((self.tmp / "rcon.log").read_text().splitlines(), [
                "backup:save-off", "backup:save-all flush", "backup:read-start"])
        finally:
            stdout, stderr = process.communicate("continue\n", timeout=30)
        self.assertEqual(process.returncode, 0, stdout + stderr)
        manager.export_world(self.options, self.media, "other", rcon=self.rcon)
        self.assertEqual((self.tmp / "rcon.log").read_text().splitlines(), [
            "backup:save-off", "backup:save-all flush", "backup:read-start",
            "backup:read-end", "backup:save-on", "export:save-off",
            "export:save-all flush", "export:save-on"])

    def test_stale_backup_lock_is_not_broken_and_export_errors_release_it(self):
        backup_dir = self.media / "backups"
        backup_dir.mkdir()
        lock = backup_dir / ".operation-lock"
        lock.mkdir()
        with self.assertRaisesRegex(RuntimeError, "verwaiste"):
            manager.export_world(self.options, self.media, "other")
        self.assertTrue(lock.is_dir())
        self.run_backup(expect_busy=True)
        self.assertTrue(lock.is_dir())

        # Use a separate fixture path; leave stale test lock for HASEC cleanup.
        with patch.dict(os.environ, BACKUP_DIR=str(self.tmp / "other-backups")):
            with self.assertRaises(RuntimeError):
                manager.export_world(self.options, self.media, "unknown")
            self.assertFalse((self.tmp / "other-backups/.operation-lock").exists())


if __name__ == "__main__":
    unittest.main()

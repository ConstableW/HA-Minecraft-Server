#!/usr/bin/env python3
"""Targeted shell integration tests: python3 tests/test_fix_b_backup.py.

Fixtures stay under .hasec-tmp for the workspace owner to clean up.
FIX_B_BASH may select Git Bash on Windows; bash, jq, python3 and tar are required.
"""
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java/rootfs/usr/local/lib/ha-minecraft"
BASH = os.environ.get("FIX_B_BASH", "bash")


class BackupTests(unittest.TestCase):
    def setUp(self):
        base = ROOT / ".hasec-tmp"
        base.mkdir(exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="fix-b-", dir=base))
        self.media = self.tmp / "media"
        self.backups = self.media / "backups"
        self.runtime = self.tmp / "runtime"
        self.backups.mkdir(parents=True)
        self.runtime.mkdir()
        self.env = dict(os.environ, MC_DATA_DIR=self.media.as_posix(),
                        BACKUP_DIR=self.backups.as_posix(),
                        RUNTIME_DATA_DIR=self.runtime.as_posix(),
                        OPTIONS_FILE=(self.tmp / "options.json").as_posix(),
                        CASE_DIR=self.tmp.as_posix(), BACKUP_MIN_INTERVAL_MINUTES="0",
                        BACKUP_RETENTION_DAYS="0", BACKUP_KEEP_LAST="0")

    def shell(self, body, success=True):
        script = f'''set -Eeuo pipefail
if [[ "${{OSTYPE}}" == msys* ]]; then
  MC_DATA_DIR="$(cygpath -u "$MC_DATA_DIR")"
  BACKUP_DIR="$(cygpath -u "$BACKUP_DIR")"
  RUNTIME_DATA_DIR="$(cygpath -u "$RUNTIME_DATA_DIR")"
  OPTIONS_FILE="$(cygpath -u "$OPTIONS_FILE")"
  CASE_DIR="$(cygpath -u "$CASE_DIR")"
fi
source "{LIB.as_posix()}/backup.sh"
server_is_running() {{ return 1; }}
fix_media_permissions() {{ :; }}
assert_fail() {{ if ( "$@" ); then echo "Expected failure: $*" >&2; exit 1; fi; }}
{body}
'''
        result = subprocess.run([BASH, "-c", script], env=self.env, cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def archive(self, name="minecraft-fixture.tar.gz", members=None):
        path = self.backups / name
        with tarfile.open(path, "w:gz") as archive:
            for member, value in members or [("world/level.dat", b"restored")]:
                if isinstance(member, str):
                    member = tarfile.TarInfo(member)
                    member.size = len(value)
                archive.addfile(member, io.BytesIO(value) if member.isfile() else None)
        return path.name

    def test_boolean_options(self):
        self.shell('''
printf '%s' '{"off":false,"on":true,"nil":null,"zero":0,"empty":""}' > "$OPTIONS_FILE"
[[ "$(bool_opt off true)" == FALSE ]]
[[ "$(bool_opt on false)" == TRUE ]]
[[ "$(bool_opt missing true)" == TRUE ]]
[[ "$(bool_opt nil false)" == FALSE ]]
[[ "$(opt zero 7)" == 0 && "$(opt empty fallback)" == "" ]]
printf '{invalid' > "$OPTIONS_FILE"
assert_fail bool_opt off true
OPTIONS_FILE="$CASE_DIR/absent"
[[ "$(bool_opt off false)" == FALSE ]]
''')

    def test_restore_start_and_world_switch_both_directions(self):
        name = self.archive(members=[("world/level.dat", b"restored"),
                                     ("second/level.dat", b"second-restored")])
        self.shell(f'''
mkdir -p "$RUNTIME_DATA_DIR/world" "$RUNTIME_DATA_DIR/world_nether" "$RUNTIME_DATA_DIR/second"
echo stale > "$RUNTIME_DATA_DIR/world/level.dat"
echo removed > "$RUNTIME_DATA_DIR/world/removed"
echo stale > "$RUNTIME_DATA_DIR/second/level.dat"
restore_backup {name}
assert_fail sync_world_to_media world
validate_world_selection world FALSE
sync_world_from_media world
sync_world_to_media world
[[ "$(cat "$MC_DATA_DIR/world/level.dat")" == restored ]]
[[ ! -e "$RUNTIME_DATA_DIR/world/removed" && ! -e "$RUNTIME_DATA_DIR/world_nether" ]]
sync_world_from_media second
[[ "$(cat "$RUNTIME_DATA_DIR/second/level.dat")" == second-restored ]]
echo played > "$RUNTIME_DATA_DIR/second/level.dat"
sync_world_to_media second
sync_world_from_media world
sync_world_from_media second
[[ "$(cat "$RUNTIME_DATA_DIR/second/level.dat")" == played ]]
restore_backup {name}
sync_world_from_media second
[[ "$(cat "$RUNTIME_DATA_DIR/second/level.dat")" == second-restored ]]
''')

    def test_failed_refresh_keeps_runtime_invalid(self):
        name = self.archive()
        self.shell(f'''
restore_backup {name}
copy_dir_contents() {{ mkdir -p "$2"; echo partial > "$2/level.dat"; return 1; }}
assert_fail sync_world_from_media world
assert_fail sync_world_to_media world
[[ "$(cat "$MC_DATA_DIR/world/level.dat")" == restored ]]
''')

    def test_rcon_failures_abort_and_resume_saving(self):
        for command in ("save-off", "save-all flush", "save-on"):
            with self.subTest(command=command):
                self.shell(f'''
server_is_running() {{ return 0; }}
ENABLE_RCON=TRUE RCON_PASSWORD=secret
: > "$CASE_DIR/rcon"
rcon_cmd() {{ echo "$1" >> "$CASE_DIR/rcon"; [[ "$1" != '{command}' ]]; }}
assert_fail create_backup failure true
[[ "$(tail -n 1 "$CASE_DIR/rcon")" == save-on ]]
[[ ! -e "$BACKUP_DIR/.last-successful-backup" && ! -d "$BACKUP_DIR/.operation-lock" ]]
[[ -z "$(find "$BACKUP_DIR" -name 'minecraft-*.tar.gz' -print)" ]]
''')

    def test_tar_and_sync_failure_resume_saving(self):
        for failure in ('tar() { return 1; }',
                        'RUNTIME_WORLD_LEVEL=world; sync_world_to_media() { return 1; }'):
            with self.subTest(failure=failure):
                self.shell(f'''
server_is_running() {{ return 0; }}
ENABLE_RCON=TRUE RCON_PASSWORD=secret
rcon_cmd() {{ echo "$1" >> "$CASE_DIR/rcon"; }}
{failure}
assert_fail create_backup failure true
[[ "$(tail -n 1 "$CASE_DIR/rcon")" == save-on ]]
[[ ! -e "$BACKUP_DIR/.last-successful-backup" && ! -d "$BACKUP_DIR/.operation-lock" ]]
''')

    def test_signal_abort_resumes_saving_and_releases_lock(self):
        self.shell('''
server_is_running() { return 0; }
ENABLE_RCON=TRUE RCON_PASSWORD=secret
rcon_cmd() { echo "$1" >> "$CASE_DIR/rcon"; }
tar() { kill -TERM "$BASHPID"; }
assert_fail create_backup interrupted true
[[ "$(tail -n 1 "$CASE_DIR/rcon")" == save-on ]]
[[ ! -e "$BACKUP_DIR/.last-successful-backup" && ! -d "$BACKUP_DIR/.operation-lock" ]]
''')

    def test_live_success_and_offline_backup(self):
        self.shell('''
server_is_running() { return 0; }
ENABLE_RCON=TRUE RCON_PASSWORD=secret
rcon_cmd() { echo "$1" >> "$CASE_DIR/rcon"; }
create_backup live true
[[ "$(cat "$CASE_DIR/rcon")" == $'save-off\nsave-all flush\nsave-on' ]]
[[ -s "$BACKUP_DIR/.last-successful-backup" ]]
server_is_running() { return 1; }
rcon_cmd() { return 1; }
ENABLE_RCON=FALSE create_backup offline true
''')

    def test_live_backup_without_saving_and_live_restore_rejected(self):
        name = self.archive()
        self.shell(f'''
server_is_running() {{ return 0; }}
ENABLE_RCON=FALSE
assert_fail create_backup disabled true
assert_fail restore_backup {name}
ENABLE_RCON=TRUE RCON_PASSWORD=secret RCON_MESSAGE_BACKUP_SAVE=FALSE
assert_fail create_backup disabled true
''')

    def test_offline_probe_requires_evidence(self):
        self.shell('''
unset -f server_is_running
pgrep() { return 0; }
assert_fail backup_server_offline
pgrep() { return 2; }
assert_fail backup_server_offline
pgrep() { return 1; }
backup_server_offline
''')

    def test_unsafe_archives_rejected_before_media_changes(self):
        members = []
        for name in ("../escape", "/absolute", "world/../../escape", "backups/overwrite",
                     "./restore-conflicts/stage"):
            members.append((name, b"bad"))
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            info = tarfile.TarInfo("world/link")
            info.type = kind
            info.linkname = "../../escape"
            members.append((info, b""))
        for index, member in enumerate(members):
            with self.subTest(member=str(member[0])):
                name = self.archive(f"minecraft-evil{index}.tar.gz", [member])
                self.shell(f'''
echo keep > "$MC_DATA_DIR/sentinel"
assert_fail restore_backup {name}
[[ "$(cat "$MC_DATA_DIR/sentinel")" == keep ]]
[[ ! -e "$BACKUP_DIR/.restore-generation" && ! -d "$BACKUP_DIR/.operation-lock" ]]
''')

    def test_original_replaced_after_validation_cannot_change_restore(self):
        name = self.archive()
        replacement = self.archive("minecraft-replacement.tar.gz", [
            ("world/level.dat", b"unvalidated"),
            ("backups/injected", b"unsafe"),
        ])
        self.shell(f'''
# Hook the exact boundary, without timing-dependent concurrent processes.
eval "$(declare -f validate_backup_archive | sed '1s/validate_backup_archive/validate_original/')"
validate_backup_archive() {{
  validate_original "$1" || return 1
  cp "$BACKUP_DIR/{replacement}" "$BACKUP_DIR/{name}"
}}
restore_backup {name}
[[ "$(cat "$MC_DATA_DIR/world/level.dat")" == restored ]]
[[ ! -e "$BACKUP_DIR/injected" && ! -d "$BACKUP_DIR/.operation-lock" ]]
[[ -z "$(find "$BACKUP_DIR" -maxdepth 1 -name '.restore-source-*' -print)" ]]
''')

    def test_restore_copy_failure_preserves_media_and_releases_lock(self):
        name = self.archive()
        self.shell(f'''
echo keep > "$MC_DATA_DIR/sentinel"
cp() {{ return 1; }}
assert_fail restore_backup {name}
[[ "$(cat "$MC_DATA_DIR/sentinel")" == keep ]]
[[ ! -e "$BACKUP_DIR/.restore-generation" && ! -d "$BACKUP_DIR/.operation-lock" ]]
[[ -z "$(find "$BACKUP_DIR" -maxdepth 1 -name '.restore-source-*' -print)" ]]
''')

    def test_restore_signal_releases_snapshot_and_lock(self):
        name = self.archive()
        self.shell(f'''
echo keep > "$MC_DATA_DIR/sentinel"
tar() {{ kill -TERM "$BASHPID"; }}
assert_fail restore_backup {name}
[[ "$(cat "$MC_DATA_DIR/sentinel")" == keep ]]
[[ ! -e "$BACKUP_DIR/.restore-generation" && ! -d "$BACKUP_DIR/.operation-lock" ]]
[[ -z "$(find "$BACKUP_DIR" -maxdepth 1 -name '.restore-source-*' -print)" ]]
''')

    def test_valid_unusual_archive_names(self):
        name = self.archive(members=[("world/space and unicode-ü", b"safe")])
        self.shell(f"restore_backup {name}")
        self.assertEqual((self.media / "world/space and unicode-ü").read_bytes(), b"safe")
        name = self.archive("minecraft-newline.tar.gz", [("world/line\nbreak", b"safe")])
        self.shell(f'validate_backup_archive "$BACKUP_DIR/{name}"')

    def test_empty_and_broken_archives_rejected(self):
        for name, data in (("minecraft-broken.tar.gz", b"invalid"),):
            (self.backups / name).write_bytes(data)
            self.shell(f"assert_fail restore_backup {name}")
        with tarfile.open(self.backups / "minecraft-empty.tar.gz", "w:gz"):
            pass
        self.shell("assert_fail restore_backup minecraft-empty.tar.gz")

    def test_lock_blocks_both_operations_during_backup(self):
        name = self.archive()
        self.shell(f'''
# Invoke contenders while the first backup owns the lock, without timing sleeps.
tar() {{
  assert_fail create_backup second true
  assert_fail restore_backup {name}
  command tar "$@"
}}
create_backup first true
[[ ! -d "$BACKUP_DIR/.operation-lock" ]]
''')

    def test_lock_blocks_both_operations_during_restore(self):
        name = self.archive()
        self.shell(f'''
tar() {{
  assert_fail create_backup second true
  assert_fail restore_backup {name}
  command tar "$@"
}}
restore_backup {name}
[[ ! -d "$BACKUP_DIR/.operation-lock" ]]
''')


if __name__ == "__main__":
    unittest.main()

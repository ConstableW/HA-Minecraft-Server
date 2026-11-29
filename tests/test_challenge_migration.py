#!/usr/bin/env python3
"""Migration of realistic pre-v2 data: nothing lost, idempotent, backup first, running challenge keeps counting."""
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from challenge_testlib import UUID_A, FakeServer, machine, write_stats

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "challenges_v1"
MIGRATION_NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.root = self.data / "challenges"
        shutil.copytree(FIXTURE, self.root)
        self.paths = machine.data_paths(self.data)
        self.originals = {path.name: path.read_bytes() for path in self.root.glob("*.json")}
        machine._MIGRATION_CHECKED.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def migrate(self):
        machine._MIGRATION_CHECKED.clear()
        return machine.ensure_migrated(self.paths, now=MIGRATION_NOW)

    def old(self, challenge_id):
        data = json.loads(self.originals["challenge-definitions.json"])
        return next(item for item in data["challenges"] if item["challenge_id"] == challenge_id)

    def test_backup_is_written_before_and_equals_original(self):
        result = self.migrate()
        self.assertTrue(result["migrated"])
        self.assertEqual(len(result["backups"]), 5)
        for name, content in self.originals.items():
            backups = list(self.root.glob(f"{name}.pre-v2-20261128T120000Z.bak"))
            self.assertEqual(len(backups), 1, name)
            self.assertEqual(backups[0].read_bytes(), content, name)
        for name in self.originals:
            self.assertEqual(json.loads((self.root / name).read_text(encoding="utf-8"))["schema_version"], 2, name)

    def test_migration_is_idempotent(self):
        self.migrate()
        after_first = {path.name: path.read_bytes() for path in self.root.glob("*")}
        second = self.migrate()
        self.assertFalse(second["migrated"])
        self.assertEqual({path.name: path.read_bytes() for path in self.root.glob("*")}, after_first)

    def test_first_load_migrates_automatically(self):
        challenges = machine.load_challenges(self.paths)
        self.assertEqual(challenges["schema_version"], 2)
        self.assertTrue(list(self.root.glob("*.pre-v2-*.bak")))

    def test_exclude_ops_values_are_kept_as_stored(self):
        # Old challenges keep their exact stored flag (true and false), the new default never applies to them.
        self.migrate()
        migrated = {item["challenge_id"]: item for item in machine.load_challenges(self.paths)["challenges"]}
        stored = [(cid, self.old(cid)["exclude_ops"]) for cid in migrated if "exclude_ops" in self.old(cid)]
        self.assertIn(True, [value for _, value in stored], "fixture needs an old true value")
        self.assertIn(False, [value for _, value in stored], "fixture needs an old false value")
        for challenge_id, value in stored:
            self.assertIs(migrated[challenge_id]["exclude_ops"], value, challenge_id)

    def test_nothing_is_lost(self):
        self.migrate()
        migrated = {item["challenge_id"]: item for item in machine.load_challenges(self.paths)["challenges"]}
        self.assertEqual(set(migrated), {"minenwoche_2026_47", "laufwoche", "spaeter", "altlast"})
        for challenge_id, new in migrated.items():
            old = self.old(challenge_id)
            legacy = new.get("legacy") or {}
            for key, value in old.items():
                if key in {"objectives", "rewards"}:
                    continue
                self.assertTrue(key in new or key in legacy, f"{challenge_id}.{key} verloren")
                if key in legacy and key not in new:
                    self.assertEqual(legacy[key], value, f"{challenge_id}.{key}")
        active = migrated["minenwoche_2026_47"]
        self.assertEqual(active["status"], "active")
        self.assertEqual(active["started_at"], "2026-11-20T18:05:00Z")
        self.assertFalse(active["exclude_ops"], "old value is kept")
        self.assertEqual(active["legacy"]["hint"], "Tipp: Effizienz V")
        self.assertEqual(active["login_text"], "Viel Glueck!")
        unsupported = active["legacy"]["rewards"]
        self.assertEqual([item["type"] for item in unsupported], ["command_template", "economy"])
        self.assertTrue(all(item["unsupported"] for item in unsupported))
        self.assertEqual(unsupported[0]["template"], "give {player} minecraft:diamond 1")
        bundle = active["reward_pool"]["bundles"][0]
        self.assertEqual(bundle[0], {"type": "title", "title": "Minenkoenig"})
        self.assertIn({"type": "temp_perk", "perk": "fly", "days": 7}, bundle)
        # Past end time of a challenge whose scheduler never existed -> manual, original kept.
        self.assertEqual(active["end_mode"], "manual")
        self.assertEqual(active["legacy"]["end_mode_vor_migration"], "scheduled")
        self.assertEqual(active["end_at"], "2026-11-27T18:00:00Z")
        stone, distance = active["objectives"]
        self.assertEqual((stone["metric"], stone["material"], stone["target_unit"], stone["target"]), ("blocks_mined", "minecraft:stone", "Stück", 1000))
        self.assertEqual((distance["metric"], distance["target_unit"], distance["target_value"], distance["target"]), ("distance_total", "cm", 100000, 100000))
        view = machine.compat_view(active)
        self.assertEqual([item["type"] for item in view["objectives"]], ["block_break", "distance_travel"])
        immediate = migrated["laufwoche"]
        self.assertEqual(immediate["start_mode"], "manual")
        self.assertEqual(immediate["legacy"]["start_mode_vor_migration"], "immediate")
        self.assertEqual(immediate["legacy"]["participant_mode"], "selected")
        self.assertEqual(immediate["legacy"]["selected_profiles"], ["profile_nacholoco"])
        self.assertEqual(immediate["legacy"]["tie_break"], "multiple_winners")
        later = migrated["spaeter"]
        self.assertEqual((later["start_mode"], later["start_at"]), ("scheduled", "2099-01-01T10:00:00Z"))
        self.assertEqual(later["objectives"][0]["metric"], "unsupported")
        self.assertTrue(any("experience_gain" in error for error in machine.validate_challenge(later)["errors"]))
        done = migrated["altlast"]
        self.assertEqual((done["status"], done["winner_profile_ids"], done["title_awarded"]["title"]), ("completed", ["profile_bea"], "Altmeister"))

    def test_progress_titles_profiles_history_stay_valid(self):
        self.migrate()
        progress = machine.load_progress(self.paths)
        old_progress = json.loads(self.originals["challenge-progress.json"])
        for profile_id, row in old_progress["progress"]["minenwoche_2026_47"].items():
            new_row = progress["progress"]["minenwoche_2026_47"][profile_id]
            for objective_id, entry in row["progress"].items():
                self.assertEqual(new_row["progress"][objective_id]["current"], entry["current"])
        self.assertEqual(progress["stat_snapshots"], old_progress["stat_snapshots"])
        self.assertEqual(progress["processed_events"], old_progress["processed_events"])
        titles = machine.load_titles(self.paths)
        self.assertEqual(titles["titles"], {"Altmeister": "profile_bea"})
        self.assertEqual(titles["holders"], {"Altmeister": ["profile_bea"]})
        self.assertEqual(len(titles["rotations"]), 1)
        profiles = {item["profile_id"]: item for item in machine.load_profiles(self.paths)["profiles"]}
        self.assertEqual(profiles["profile_bea"]["current_title"], "Altmeister")
        self.assertEqual(profiles["profile_nacholoco"]["tags"], ["family"])
        self.assertEqual(len(machine.load_history(self.paths)["completed"]), 1)
        # Overview (old UI) must not re-assign titles after migration.
        machine.overview(self.paths)
        self.assertEqual(machine.load_titles(self.paths)["titles"], {"Altmeister": "profile_bea"})

    def test_running_challenge_keeps_counting_after_migration(self):
        self.migrate()
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 125500}, mined={"stone": 1350})
        machine.scheduler_tick(self.paths, now=MIGRATION_NOW + timedelta(seconds=10), data_dir=self.data, active_world="world")
        row = machine.load_progress(self.paths)["progress"]["minenwoche_2026_47"]["profile_nacholoco"]["progress"]
        self.assertEqual(row["mine_stone"]["current"], 350)
        self.assertEqual(row["wegstrecke"]["current"], 25500)
        # The planned challenge that used to say "immediate" does not start by surprise.
        self.assertEqual(machine.get_challenge_raw(self.paths, "laufwoche")["status"], "planned")
        # Ending it uses the explicit former effects for the unique winner.
        machine.record_progress_event(self.paths, {"event_id": "x1", "challenge_id": "minenwoche_2026_47", "profile_id": "profile_bea", "objective_id": "mine_stone", "amount": 880}, now=MIGRATION_NOW)
        machine.record_progress_event(self.paths, {"event_id": "x2", "challenge_id": "minenwoche_2026_47", "profile_id": "profile_bea", "objective_id": "wegstrecke", "amount": 96000}, now=MIGRATION_NOW)
        snapshot = machine.complete_challenge(self.paths, "minenwoche_2026_47", now=MIGRATION_NOW + timedelta(minutes=1))
        self.assertEqual(snapshot["winner_profile_ids"], ["profile_bea"])
        server = FakeServer(online=["Bea"])
        machine.scheduler_tick(self.paths, now=MIGRATION_NOW + timedelta(minutes=2), executor=server)
        self.assertIn("lp user 22222222-2222-4222-8222-222222222222 parent addtemp challenge_fly 7d replace", server.sent("lp user"))
        self.assertEqual(machine.load_titles(self.paths)["titles"]["Minenkoenig"], "profile_bea")
        self.assertFalse(any("diamond" in command for command in server.commands), "old command templates never run")

    def test_corrupt_file_is_left_alone(self):
        (self.root / "challenge-titles.json").write_text("{kaputt", encoding="utf-8")
        result = self.migrate()
        self.assertTrue(result["migrated"])
        self.assertEqual((self.root / "challenge-titles.json").read_text(encoding="utf-8"), "{kaputt")
        copies = list(self.root.glob("challenge-titles.json.corrupt-*.bak"))
        self.assertEqual([path.read_text(encoding="utf-8") for path in copies], ["{kaputt"])


if __name__ == "__main__":
    unittest.main()

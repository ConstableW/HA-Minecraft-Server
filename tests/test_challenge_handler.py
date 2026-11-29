#!/usr/bin/env python3
"""plugin_browser.challenge_action: shared actions and replacement of the old raw-field form.

The handler is exercised without HTTP: form parsing, rendering and RCON are replaced by recorders,
everything else (challenge_machine, challenge_api, files) is real.
"""
import importlib.util
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from challenge_testlib import LIB, T0, TZ, UUID_A, UUID_B, add_players, api, machine, payload, write_stats

HANDLER_MODULE = LIB / "plugin_browser.py"
ENV_KEYS = {
    "MINECRAFT_DATA_DIR": None,
    "MINECRAFT_CHALLENGE_MODULE": str(LIB / "challenge_machine.py"),
    "MINECRAFT_CHALLENGE_API_MODULE": str(LIB / "challenge_api.py"),
    "MINECRAFT_PERMISSIONS_MODULE": str(LIB / "permissions_manager.py"),
}


def load_plugin_browser(data_dir):
    saved = {key: os.environ.get(key) for key in ENV_KEYS}
    try:
        for key, value in ENV_KEYS.items():
            os.environ[key] = str(data_dir) if value is None else value
        spec = importlib.util.spec_from_file_location("plugin_browser_under_test", HANDLER_MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class FakePermissions:
    def __init__(self):
        self.rotated = []

    def data_paths(self, data_dir):
        return {}

    def ensure_managed_challenge_groups(self, paths, options, rcon, actor):
        return {}

    def rotate_exclusive_winner(self, paths, options, rcon, profiles, winner, actor):
        self.rotated.append(winner)
        return {}


class HandlerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name).resolve()
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))
        self.pb = load_plugin_browser(self.data)
        self.pb.DATA_DIR = self.data
        self.messages = []
        self.rcon = []
        self.permissions = FakePermissions()
        self.form = {}
        pb = self.pb
        pb.load_options = lambda: {}
        pb.parse_urlencoded_form = lambda handler: dict(self.form)
        pb.rcon_command = lambda options, command, timeout=5: self.rcon.append(command)
        pb.status_payload = lambda: {"worlds_dynamic": []}
        pb.challenge_overview = lambda status, options: {"profiles": machine.load_profiles(self.paths)["profiles"]}
        pb.load_permissions_module = lambda: self.permissions
        self.handler = pb.PluginBrowser.__new__(pb.PluginBrowser)
        self.handler.is_admin = lambda options: True
        self.handler.render_index = lambda message="", **kwargs: self.messages.append((message, kwargs.get("tab")))

    def tearDown(self):
        self.tmp.cleanup()

    def act(self, action, **form):
        self.form = form
        self.messages.clear()
        self.handler.challenge_action(action)
        self.assertEqual(len(self.messages), 1, self.messages)
        return self.messages[0][0]

    def stored(self):
        return {item["challenge_id"]: item for item in machine.load_challenges(self.paths)["challenges"]}

    def tick(self, now):
        return machine.scheduler_tick(self.paths, now=now, data_dir=self.data, active_world="world", tz_name=TZ)

    def running_with_winner(self):
        created = api.create(self.paths, payload("Laufen", "walk", 100, "m"), T0)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 20000})
        self.tick(T0 + timedelta(seconds=20))
        return created["challenge_id"]


class DuplicateDeleteCompleteTests(HandlerCase):
    def test_duplicate_creates_a_clean_planned_copy(self):
        challenge_id = self.running_with_winner()
        message = self.act("duplicate", challenge_id=challenge_id)
        self.assertEqual(message, "Challenge wurde dupliziert.")
        copies = [item for cid, item in self.stored().items() if cid != challenge_id]
        self.assertEqual(len(copies), 1)
        copy = copies[0]
        self.assertEqual(copy["status"], "planned")
        self.assertEqual(copy["name"], "Laufen Kopie")
        for key in ("started_at", "winner_profile_ids", "completed_at"):
            self.assertNotIn(key, copy)
        self.assertEqual(self.messages[0][1], "challenges")
        self.assertEqual(self.stored()[challenge_id]["status"], "active", "original untouched")

    def test_duplicate_unknown_challenge_reports_an_error_not_a_crash(self):
        message = self.act("duplicate", challenge_id="gibt_es_nicht")
        self.assertTrue(message.startswith("Challenge-Aktion fehlgeschlagen:"), message)
        self.assertIn("nicht gefunden", message)

    def test_delete_planned_challenge(self):
        created = api.create(self.paths, payload("Weg damit", "walk", 100, "m"), T0)
        message = self.act("delete", challenge_id=created["challenge_id"])
        self.assertEqual(message, "Challenge wurde geloescht.")
        self.assertEqual(self.stored(), {})
        self.assertEqual(self.rcon, [], "nothing announced for a planned challenge")

    def test_delete_running_challenge_is_refused_by_api(self):
        challenge_id = self.running_with_winner()
        message = self.act("delete", challenge_id=challenge_id)
        self.assertIn("erst beenden", message)
        self.assertEqual(self.stored()[challenge_id]["status"], "active")
        self.assertEqual(self.rcon, [])

    def test_complete_with_winner_uses_the_single_completion_path(self):
        challenge_id = self.running_with_winner()
        message = self.act("complete", challenge_id=challenge_id)
        self.assertEqual(message, "Challenge wurde abgeschlossen und archiviert.")
        finished = self.stored()[challenge_id]
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["winner_profile_ids"], [self.ids["Alex"]])
        self.assertEqual(self.permissions.rotated, [], "UI must not duplicate backend reward effects")
        self.assertEqual(len(machine.load_history(self.paths)["completed"]), 1)
        grants = [grant for grant in machine.load_reward_state(self.paths)["grants"].values() if grant["challenge_id"] == challenge_id]
        self.assertTrue(grants and all(grant["status"] == "pending" for grant in grants), "rewards are queued in the journal")
        self.assertEqual(self.rcon, [], "announcements are handled by the reward journal")
        # A second click must not announce or grant twice.
        before = len(grants)
        self.act("complete", challenge_id=challenge_id)
        self.assertEqual(len([grant for grant in machine.load_reward_state(self.paths)["grants"].values() if grant["challenge_id"] == challenge_id]), before)

    def test_complete_without_winner_is_completed_not_unknown_action(self):
        created = api.create(self.paths, payload("Niemand", "walk", 100, "m"), T0)
        api.start(self.paths, created["challenge_id"], T0)
        message = self.act("complete", challenge_id=created["challenge_id"])
        self.assertEqual(message, "Challenge wurde abgeschlossen und archiviert.")
        finished = self.stored()[created["challenge_id"]]
        self.assertEqual((finished["status"], finished["winner_profile_ids"]), ("completed", []))
        self.assertEqual(self.permissions.rotated, [])
        self.assertEqual(self.rcon, [])

    def test_complete_of_a_not_running_challenge_is_refused_with_a_message(self):
        created = api.create(self.paths, payload("Geplant", "walk", 100, "m"), T0)
        message = self.act("complete", challenge_id=created["challenge_id"])
        self.assertTrue(message.startswith("Challenge-Aktion fehlgeschlagen:"), message)
        self.assertEqual(self.stored()[created["challenge_id"]]["status"], "planned")

    def test_unknown_action_and_non_admin(self):
        self.assertEqual(self.act("nonsense"), "Unbekannte Challenge-Aktion.")
        self.handler.is_admin = lambda options: False
        self.messages.clear()
        self.handler.challenge_action("duplicate")
        self.assertIn("nur im Adminmodus", self.messages[0][0])

    def test_start_pause_resume_use_api(self):
        created = api.create(self.paths, payload("Start", "walk", 100, "m"), T0)
        cid = created["challenge_id"]
        self.assertEqual(self.act("start", challenge_id=cid), "Challenge wurde gestartet.")
        self.assertEqual(self.stored()[cid]["status"], "active")
        self.act("pause", challenge_id=cid)
        self.assertEqual(self.stored()[cid]["status"], "paused")
        self.act("resume", challenge_id=cid)
        self.assertEqual(self.stored()[cid]["status"], "active")


class TimingFieldsThroughHandlerTests(HandlerCase):
    """Local-time form replaces old UTC/raw fields; server validation precedes saving."""

    def form_for(self, **extra):
        form = {"source_id": "weitwanderer", "target_0": "100", "duration_days": "1",
                "start_local": "2026-07-03T18:00", "reward_id": "source", "exclude_ops": "true"}
        form.update(extra)
        return form

    def save(self, **extra):
        message = self.act("launch", **self.form_for(**extra))
        self.assertTrue(message.startswith("Challenge wurde geplant"), message)
        return list(self.stored().values())[-1]

    def test_scheduled_local_start_and_duration_are_evaluated(self):
        saved = self.save()
        start = datetime(2026, 7, 3, 16, tzinfo=timezone.utc)
        self.assertEqual(saved["start_at"], machine.iso(start))
        self.assertEqual(self.tick(start - timedelta(seconds=1))["started"], [])
        self.assertEqual(self.tick(start)["started"], [saved["challenge_id"]])
        self.assertEqual(self.tick(start + timedelta(hours=23))["ended"], [])
        self.assertEqual(len(self.tick(start + timedelta(days=1))["ended"]), 1)

    def test_duration_counts_from_real_start_after_downtime(self):
        saved = self.save()
        late = datetime(2026, 7, 4, 16, tzinfo=timezone.utc)
        self.tick(late)
        self.assertEqual(self.stored()[saved["challenge_id"]]["end_at"], machine.iso(late + timedelta(days=1)))

    def test_invalid_time_is_refused_without_saving(self):
        message = self.act("launch", **self.form_for(start_local="not a date"))
        self.assertIn("fehlgeschlagen", message)
        self.assertEqual(self.stored(), {})

    def test_forged_status_is_not_a_form_input(self):
        for status in ("active", "completed", "paused"):
            self.save(status=status)
        self.assertEqual({item["status"] for item in self.stored().values()}, {"planned"})
        self.assertEqual(machine.load_progress(self.paths)["progress"], {})

    def test_old_raw_field_endpoint_is_no_longer_available(self):
        self.assertEqual(self.act("save_challenge", name="Old", status="active", objective_1_target="10000"), "Unbekannte Challenge-Aktion.")
        self.assertEqual(self.stored(), {})

    def test_forged_end_time_cannot_override_form_duration(self):
        saved = self.save(end_at="2020-01-01T00:00:00Z", end_mode="scheduled")
        self.assertEqual(saved["end_mode"], "duration")
        self.assertEqual(saved["end_at"], "")


if __name__ == "__main__":
    unittest.main()

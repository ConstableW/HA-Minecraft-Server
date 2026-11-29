#!/usr/bin/env python3
"""plugin_browser.challenge_action (old UI handler): duplicate, delete, complete and the timing fields (D1/D2).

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

    def test_delete_running_challenge_archives_progress_and_announces(self):
        challenge_id = self.running_with_winner()
        message = self.act("delete", challenge_id=challenge_id)
        self.assertEqual(message, "Challenge wurde geloescht.")
        self.assertEqual(self.stored(), {})
        history = machine.load_history(self.paths)["completed"]
        self.assertEqual([item["archive_reason"] for item in history], ["deleted_while_running"])
        self.assertEqual(len(self.rcon), 1)
        self.assertTrue(self.rcon[0].startswith("say [Challenge] Laufen wurde geloescht"))

    def test_complete_with_winner_uses_the_single_completion_path(self):
        challenge_id = self.running_with_winner()
        message = self.act("complete", challenge_id=challenge_id)
        self.assertEqual(message, "Challenge wurde abgeschlossen und archiviert.")
        finished = self.stored()[challenge_id]
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["winner_profile_ids"], [self.ids["Alex"]])
        self.assertEqual(self.permissions.rotated, [self.ids["Alex"]])
        self.assertEqual(len(machine.load_history(self.paths)["completed"]), 1)
        grants = [grant for grant in machine.load_reward_state(self.paths)["grants"].values() if grant["challenge_id"] == challenge_id]
        self.assertTrue(grants and all(grant["status"] == "pending" for grant in grants), "rewards are queued in the journal")
        self.assertTrue(any(command.startswith("say [Challenge]") for command in self.rcon))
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

    def test_start_and_deactivate_still_work(self):
        created = api.create(self.paths, payload("Start", "walk", 100, "m"), T0)
        self.assertEqual(self.act("start", challenge_id=created["challenge_id"]), "Challenge wurde gestartet und live angekuendigt.")
        self.assertEqual(self.stored()[created["challenge_id"]]["status"], "active")
        self.assertEqual(self.act("deactivate", challenge_id=created["challenge_id"]), "Challenge wurde deaktiviert.")
        self.assertEqual(self.stored()[created["challenge_id"]]["status"], "planned")


class TimingFieldsThroughHandlerTests(HandlerCase):
    """D2: the old form's timing fields (UTC) are now evaluated by the scheduler."""

    def form_for(self, **extra):
        form = {
            "challenge_id": "",
            "name": "Zeitplan",
            "description": "Test",
            "objective_1_id": "ziel",
            "objective_1_name": "Ziel",
            "objective_1_type": "distance_travel",
            "objective_1_material": "",
            "objective_1_target": "10000",
            "objective_1_world_scope": "all",
            "winner_mode": "first_completion",
            "status": "planned",
            "start_mode": "manual",
            "start_at": "",
            "end_mode": "manual",
            "end_at": "",
            "duration_seconds": "0",
        }
        form.update(extra)
        return form

    def save(self, **extra):
        message = self.act("save_challenge", **self.form_for(**extra))
        self.assertTrue(message.startswith("Challenge wurde geplant"), message)
        return list(self.stored().values())[-1]

    def test_scheduled_start_and_scheduled_end_are_evaluated(self):
        start = T0 + timedelta(hours=2)
        end = start + timedelta(hours=5)
        saved = self.save(start_mode="scheduled", start_at=machine.iso(start), end_mode="scheduled", end_at=machine.iso(end))
        self.assertEqual((saved["status"], saved["start_at"], saved["end_at"]), ("planned", machine.iso(start), machine.iso(end)))
        self.assertEqual(self.tick(start - timedelta(minutes=1))["started"], [])
        self.assertEqual(self.tick(start + timedelta(seconds=1))["started"], [saved["challenge_id"]])
        self.assertEqual(self.stored()[saved["challenge_id"]]["status"], "active")
        self.assertEqual(self.tick(end - timedelta(minutes=1))["ended"], [])
        ended = self.tick(end + timedelta(seconds=1))["ended"]
        self.assertEqual([item["challenge_id"] for item in ended], [saved["challenge_id"]])
        self.assertEqual(self.stored()[saved["challenge_id"]]["status"], "completed")

    def test_duration_counts_from_the_real_start(self):
        saved = self.save(start_mode="immediate", end_mode="duration", duration_seconds="3600")
        self.assertEqual(self.stored()[saved["challenge_id"]]["duration_seconds"], 3600)
        self.assertEqual(self.tick(T0)["started"], [saved["challenge_id"]])
        running = self.stored()[saved["challenge_id"]]
        started = machine.parse_utc(running["started_at"])
        self.assertEqual(running["end_at"], machine.iso(started + timedelta(hours=1)))
        self.assertEqual(self.tick(started + timedelta(minutes=59))["ended"], [])
        self.assertEqual(len(self.tick(started + timedelta(minutes=61))["ended"]), 1)

    def test_editing_a_running_challenge_keeps_start_and_recomputes_duration_end(self):
        saved = self.save(start_mode="immediate", end_mode="duration", duration_seconds="3600")
        self.tick(T0)
        started = machine.parse_utc(self.stored()[saved["challenge_id"]]["started_at"])
        self.form = self.form_for(challenge_id=saved["challenge_id"], start_mode="immediate", end_mode="duration", duration_seconds="7200", status="active")
        self.messages.clear()
        self.handler.challenge_action("save_challenge")
        edited = self.stored()[saved["challenge_id"]]
        self.assertEqual(edited["status"], "active")
        self.assertEqual(edited["started_at"], machine.iso(started))
        self.assertEqual(edited["end_at"], machine.iso(started + timedelta(hours=2)))

    def test_invalid_timing_is_saved_but_reported_and_never_started(self):
        message = self.act("save_challenge", **self.form_for(start_mode="scheduled", start_at=""))
        self.assertIn("ungueltig", message)
        saved = list(self.stored().values())[-1]
        self.assertIn("start_at", machine.validate_challenge(self.stored()[saved["challenge_id"]])["field_errors"])
        self.assertEqual(self.tick(T0 + timedelta(days=30))["started"], [])
        self.assertEqual(self.stored()[saved["challenge_id"]]["status"], "planned")

    def test_forged_status_cannot_create_a_running_challenge(self):
        for status in ("active", "completed", "paused"):
            with self.subTest(status=status):
                self.act("save_challenge", **self.form_for(name=f"Gefälscht {status}", status=status))
        self.assertEqual({item["status"] for item in self.stored().values()}, {"planned"})
        self.assertEqual(machine.load_progress(self.paths)["progress"], {})

    def test_past_end_time_of_the_form_does_not_end_a_planned_challenge(self):
        saved = self.save(end_mode="scheduled", end_at="2020-01-01T00:00:00Z")
        self.assertEqual(self.tick(datetime(2026, 7, 1, tzinfo=timezone.utc))["ended"], [])
        self.assertEqual(self.stored()[saved["challenge_id"]]["status"], "planned")


if __name__ == "__main__":
    unittest.main()

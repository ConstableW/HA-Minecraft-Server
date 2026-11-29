#!/usr/bin/env python3
"""Challenge core: parallel challenges, late join, OPs, login message, scheduler, units, tie-break."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from challenge_testlib import (
    T0, TZ, UUID_A, UUID_B, UUID_C, FakeServer, add_players, api, machine, payload, progress_of, tellraw_json, write_stats,
)


class ParallelChallengeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, now, **kwargs):
        return machine.scheduler_tick(self.paths, now=now, data_dir=self.data, active_world="world", tz_name=TZ, **kwargs)

    def test_parallel_challenges_count_separately(self):
        walk = api.create(self.paths, payload("Laufen", "on_foot", 100, "m"), T0)
        mine = api.create(self.paths, payload("Steine", "blocks_mined", 10, "Stück", "minecraft:stone"), T0)
        api.start(self.paths, walk["challenge_id"], T0)
        api.start(self.paths, mine["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 1000}, mined={"stone": 5})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0}, mined={"stone": 0})
        self.tick(T0 + timedelta(seconds=10))  # baseline
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 6000, "sprint_one_cm": 1000}, mined={"stone": 8})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0}, mined={"stone": 4})
        self.tick(T0 + timedelta(seconds=20))
        self.assertEqual(progress_of(self.paths, walk["challenge_id"], self.ids["Alex"]), 6000)
        self.assertEqual(progress_of(self.paths, mine["challenge_id"], self.ids["Alex"]), 3)
        self.assertEqual(progress_of(self.paths, walk["challenge_id"], self.ids["Bea"]), 0)
        self.assertEqual(progress_of(self.paths, mine["challenge_id"], self.ids["Bea"]), 4)
        # A third challenge on the same metric starts later and only counts from its own baseline.
        later = api.create(self.paths, payload("Laufen 2", "on_foot", 100, "m"), T0)
        api.start(self.paths, later["challenge_id"], T0 + timedelta(seconds=25))
        self.tick(T0 + timedelta(seconds=30))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 6500, "sprint_one_cm": 1000}, mined={"stone": 8})
        self.tick(T0 + timedelta(seconds=40))
        self.assertEqual(progress_of(self.paths, later["challenge_id"], self.ids["Alex"]), 500)
        self.assertEqual(progress_of(self.paths, walk["challenge_id"], self.ids["Alex"]), 6500)
        self.assertEqual(len([item for item in machine.load_challenges(self.paths)["challenges"] if item["status"] == "active"]), 3)

    def test_late_join_uses_baseline_so_old_stats_do_not_count(self):
        walk = api.create(self.paths, payload("Laufen", "walk", 100, "m"), T0)
        api.start(self.paths, walk["challenge_id"], T0)
        self.tick(T0 + timedelta(seconds=10))
        # Carla joins later with a large history.
        write_stats(self.data, UUID_C, custom={"walk_one_cm": 5_000_000})
        self.tick(T0 + timedelta(minutes=5), online_players=["Carla"])
        cache = self.data / "usercache.json"
        self.assertFalse(cache.exists())
        carla = add_players(self.paths, ("Carla", UUID_C))["Carla"]
        self.tick(T0 + timedelta(minutes=6))
        self.assertEqual(progress_of(self.paths, walk["challenge_id"], carla), 0)
        write_stats(self.data, UUID_C, custom={"walk_one_cm": 5_000_700})
        self.tick(T0 + timedelta(minutes=7))
        self.assertEqual(progress_of(self.paths, walk["challenge_id"], carla), 700)

    def test_online_player_profile_is_created_from_usercache(self):
        (self.data / "usercache.json").write_text(json.dumps([{"name": "Dora", "uuid": "44444444-4444-4444-8444-444444444444", "expiresOn": "x"}]), encoding="utf-8")
        walk = api.create(self.paths, payload("Laufen", "walk", 100, "m"), T0)
        api.start(self.paths, walk["challenge_id"], T0)
        self.tick(T0 + timedelta(seconds=10), online_players=["Dora"])
        profiles = machine.load_profiles(self.paths)["profiles"]
        dora = [profile for profile in profiles if profile["accounts"][0]["name"] == "Dora"][0]
        self.assertEqual(dora["accounts"][0]["uuid"], "44444444-4444-4444-8444-444444444444")
        self.assertIn(dora["profile_id"], machine.load_progress(self.paths)["progress"][walk["challenge_id"]])

    def test_exclude_ops_on_and_off(self):
        (self.data / "ops.json").write_text(json.dumps([{"uuid": UUID_A, "name": "Alex", "level": 4}]), encoding="utf-8")
        with_ops_excluded = api.create(self.paths, payload("Ohne OPs", "walk", 10, "m", exclude_ops=True), T0)
        with_ops = api.create(self.paths, payload("Mit OPs", "walk", 10, "m", exclude_ops=False), T0)
        self.assertTrue(with_ops_excluded["exclude_ops"], "explicit exclude_ops=true excludes OPs")
        self.assertFalse(with_ops["exclude_ops"])
        api.start(self.paths, with_ops_excluded["challenge_id"], T0)
        api.start(self.paths, with_ops["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 2000})
        self.tick(T0 + timedelta(seconds=20))
        progress = machine.load_progress(self.paths)["progress"]
        self.assertNotIn(self.ids["Alex"], progress[with_ops_excluded["challenge_id"]])
        self.assertIn(self.ids["Bea"], progress[with_ops_excluded["challenge_id"]])
        self.assertEqual(progress_of(self.paths, with_ops["challenge_id"], self.ids["Alex"]), 1000)
        # OP status gained mid-run: row kept but flagged, never counted, never a winner.
        (self.data / "ops.json").write_text(json.dumps([{"uuid": UUID_A, "name": "Alex"}, {"uuid": UUID_B, "name": "Bea"}]), encoding="utf-8")
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=30))
        row = machine.load_progress(self.paths)["progress"][with_ops_excluded["challenge_id"]][self.ids["Bea"]]
        self.assertEqual(row["excluded"], "op")
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 5000})
        self.tick(T0 + timedelta(seconds=40))
        self.assertEqual(progress_of(self.paths, with_ops_excluded["challenge_id"], self.ids["Bea"]), 0)
        ended = api.end(self.paths, with_ops_excluded["challenge_id"], T0 + timedelta(minutes=1))
        self.assertEqual(ended["winner_profile_ids"], [])

    def test_login_message_exactly_once_per_player_and_challenge(self):
        server = FakeServer(online=["Alex"])
        first = api.create(self.paths, payload("Weitwanderer", "on_foot", 5, "km", end_mode="duration", duration_seconds=7 * 86400), T0)
        api.start(self.paths, first["challenge_id"], T0)
        self.tick(T0 + timedelta(seconds=10), executor=server)
        messages = server.sent("tellraw Alex ")
        self.assertEqual(len(messages), 1)
        target, parts = tellraw_json(messages[0])
        text = "".join(part["text"] for part in parts)
        self.assertIn("Weitwanderer", text)
        self.assertIn("5 km", text)
        self.assertIn("2× Diamant", text)
        self.assertIn("08.07.2026 12:00 Uhr", text)  # end in local time (CEST)
        self.tick(T0 + timedelta(seconds=20), executor=server)
        self.assertEqual(len(server.sent("tellraw Alex ")), 1)
        # Fresh process (cache cleared) still remembers: persistent.
        machine._MIGRATION_CHECKED.clear()
        self.tick(T0 + timedelta(seconds=30), executor=FakeServer(online=["Alex"]))
        self.assertEqual(len(machine.load_progress(self.paths)["login_notified"][first["challenge_id"]]), 1)
        # Second challenge -> exactly one new message; Bea comes online -> gets both.
        second = api.create(self.paths, payload("Erzbaron", "blocks_mined", 64, "Stück", "minecraft:iron_ore"), T0)
        api.start(self.paths, second["challenge_id"], T0 + timedelta(seconds=35))
        server.online = ["Alex", "Bea"]
        self.tick(T0 + timedelta(seconds=40), executor=server)
        alex = server.sent("tellraw Alex ")
        self.assertEqual(len(alex), 2)
        self.assertIn("Erzbaron", alex[1])
        self.assertEqual(len(server.sent("tellraw Bea ")), 2)
        self.tick(T0 + timedelta(seconds=50), executor=server)
        self.assertEqual(len(server.sent("tellraw ")), 4)

    def test_login_message_is_json_encoded(self):
        server = FakeServer(online=["Alex"])
        created = api.create(self.paths, payload('Böse "Challenge"', "walk", 1, "m", login_text='Hallo"}, {"text":"x'), T0)
        api.start(self.paths, created["challenge_id"], T0)
        self.tick(T0 + timedelta(seconds=10), executor=server)
        target, parts = tellraw_json(server.sent("tellraw ")[0])
        self.assertEqual(target, "Alex")
        joined = "".join(part["text"] for part in parts)
        self.assertIn('Böse "Challenge"', joined)
        self.assertIn('Hallo"}, {"text":"x', joined)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))

    def tearDown(self):
        self.tmp.cleanup()

    def status(self, challenge_id):
        return machine.get_challenge_raw(self.paths, challenge_id)["status"]

    def tick(self, now, **kwargs):
        return machine.scheduler_tick(self.paths, now=now, data_dir=self.data, active_world="world", tz_name=TZ, **kwargs)

    def test_immediate_start(self):
        created = api.create(self.paths, payload("Sofort", "walk", 10, "m", start="now"), T0, TZ)
        self.assertEqual(created["status"], "planned")
        result = self.tick(T0)
        self.assertEqual(result["started"], [created["challenge_id"]])
        self.assertEqual(self.status(created["challenge_id"]), "active")

    def test_manual_start_never_starts_by_itself(self):
        created = api.create(self.paths, payload("Manuell", "walk", 10, "m"), T0, TZ)
        self.tick(T0 + timedelta(days=30))
        self.assertEqual(self.status(created["challenge_id"]), "planned")

    def test_scheduled_start_on_dst_day(self):
        # 29.03.2026: clocks jump to CEST; 10:00 local = 08:00 UTC.
        created = api.create(self.paths, payload("Geplant", "walk", 10, "m", start_local="2026-03-29 10:00"), T0, TZ)
        self.assertEqual(created["start_at"], "2026-03-29T08:00:00Z")
        self.tick(datetime(2026, 3, 29, 7, 59, 50, tzinfo=timezone.utc))
        self.assertEqual(self.status(created["challenge_id"]), "planned")
        self.tick(datetime(2026, 3, 29, 8, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(self.status(created["challenge_id"]), "active")

    def test_invalid_scheduled_challenge_is_not_started_and_reports_once(self):
        created = api.create(self.paths, payload("Geplant", "walk", 10, "m", start="now"), T0, TZ)
        raw = machine.load_challenges(self.paths)
        raw["challenges"][0]["objectives"][0]["target_value"] = 0
        raw["challenges"][0]["objectives"][0]["target"] = 0
        machine.save_challenges(self.paths, raw)
        first = self.tick(T0)
        second = self.tick(T0 + timedelta(seconds=10))
        self.assertEqual(self.status(created["challenge_id"]), "planned")
        self.assertEqual(len(first["log"]), 1)
        self.assertEqual(second["log"], [])

    def test_duration_end(self):
        created = api.create(self.paths, payload("Stunde", "walk", 1000, "m", end_mode="duration", duration_seconds=3600), T0, TZ)
        api.start(self.paths, created["challenge_id"], T0)
        self.assertEqual(machine.get_challenge_raw(self.paths, created["challenge_id"])["end_at"], "2026-07-01T11:00:00Z")
        self.tick(T0 + timedelta(minutes=59, seconds=59))
        self.assertEqual(self.status(created["challenge_id"]), "active")
        result = self.tick(T0 + timedelta(hours=1))
        self.assertEqual(result["ended"][0]["reason"], "duration")
        self.assertEqual(self.status(created["challenge_id"]), "completed")

    def test_scheduled_end_across_dst_switch(self):
        # 25.10.2026: back to CET; 12:00 local = 11:00 UTC.
        created = api.create(self.paths, payload("Herbst", "walk", 1000, "m", end_local="2026-10-25 12:00"), T0, TZ)
        self.assertEqual(created["end_at"], "2026-10-25T11:00:00Z")
        api.start(self.paths, created["challenge_id"], datetime(2026, 10, 20, tzinfo=timezone.utc))
        self.tick(datetime(2026, 10, 25, 10, 59, tzinfo=timezone.utc))
        self.assertEqual(self.status(created["challenge_id"]), "active")
        self.tick(datetime(2026, 10, 25, 11, 0, tzinfo=timezone.utc))
        self.assertEqual(self.status(created["challenge_id"]), "completed")

    def test_first_completion_ends_and_queues_rewards_once(self):
        created = api.create(self.paths, payload("Erster", "walk", 10, "m", end_mode="first_completion"), T0, TZ)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 400})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 1500})
        result = self.tick(T0 + timedelta(seconds=20))
        self.assertEqual(result["ended"][0]["reason"], "first_completion")
        self.assertEqual(result["ended"][0]["winner_profile_ids"], [self.ids["Bea"]])
        grants = machine.load_reward_state(self.paths)["grants"]
        self.assertEqual(len(grants), 1)
        self.tick(T0 + timedelta(seconds=30))
        self.assertEqual(len(machine.load_reward_state(self.paths)["grants"]), 1)
        history = machine.load_history(self.paths)["completed"]
        self.assertEqual(len([item for item in history if item["challenge_id"] == created["challenge_id"]]), 1)

    def test_tie_break_earlier_at_goal_wins(self):
        created = api.create(self.paths, payload("Zombies", "mobs_killed", 5, "Stück", "minecraft:zombie", winner_mode="highest_value_at_end"), T0, TZ)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, killed={"zombie": 0})
        write_stats(self.data, UUID_B, killed={"zombie": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_B, killed={"zombie": 7})
        self.tick(T0 + timedelta(seconds=20))
        write_stats(self.data, UUID_A, killed={"zombie": 7})
        self.tick(T0 + timedelta(seconds=30))
        ended = api.end(self.paths, created["challenge_id"], T0 + timedelta(minutes=1))
        self.assertEqual(ended["winner_profile_ids"], [self.ids["Bea"]], "same value, Bea reached it first")
        self.assertEqual(progress_of(self.paths, created["challenge_id"], self.ids["Alex"]), 7, "highest value mode is not capped")

    def test_first_completion_tie_break_by_completion_time(self):
        created = api.create(self.paths, payload("Laufen", "walk", 10, "m"), T0, TZ)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 1000})
        self.tick(T0 + timedelta(seconds=20))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 3000})
        self.tick(T0 + timedelta(seconds=30))
        ended = api.end(self.paths, created["challenge_id"], T0 + timedelta(minutes=1))
        self.assertEqual(ended["winner_profile_ids"], [self.ids["Bea"]])

    def test_world_scope_only_counts_in_that_world(self):
        created = api.create(self.paths, payload("Nur Welt2", "walk", 1000, "m"), T0, TZ)
        raw = machine.load_challenges(self.paths)
        raw["challenges"][0]["objectives"][0]["world_scope"] = "welt2"
        machine.save_challenges(self.paths, raw)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, world="world", custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, world="world", custom={"walk_one_cm": 900})
        self.tick(T0 + timedelta(seconds=20))
        self.assertEqual(progress_of(self.paths, created["challenge_id"], self.ids["Alex"]), 0)
        write_stats(self.data, UUID_A, world="welt2", custom={"walk_one_cm": 100})
        machine.scheduler_tick(self.paths, now=T0 + timedelta(seconds=30), data_dir=self.data, active_world="welt2")
        write_stats(self.data, UUID_A, world="welt2", custom={"walk_one_cm": 400})
        machine.scheduler_tick(self.paths, now=T0 + timedelta(seconds=40), data_dir=self.data, active_world="welt2")
        self.assertEqual(progress_of(self.paths, created["challenge_id"], self.ids["Alex"]), 300)

    def test_idle_tick_writes_nothing(self):
        created = api.create(self.paths, payload("Laufen", "walk", 100, "m"), T0)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 10})
        self.tick(T0 + timedelta(seconds=10))
        before = {path.name: (path.stat().st_mtime_ns, path.stat().st_size) for path in self.paths["root"].iterdir()}
        self.tick(T0 + timedelta(seconds=20))
        self.tick(T0 + timedelta(seconds=30), executor=FakeServer(online=[]))
        after = {path.name: (path.stat().st_mtime_ns, path.stat().st_size) for path in self.paths["root"].iterdir()}
        self.assertEqual(after, before)

    def test_tick_cli_runs_without_rcon(self):
        import os
        import subprocess
        import sys

        env = {key: value for key, value in os.environ.items() if key not in {"ENABLE_RCON", "RCON_PASSWORD"}}
        result = subprocess.run(
            [sys.executable, str(machine.Path(machine.__file__)), "tick", str(self.data), "world"],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("log", json.loads(result.stdout))


class TimeZoneTests(unittest.TestCase):
    def test_local_to_utc_dst(self):
        self.assertEqual(machine.iso(machine.local_to_utc("2026-03-28 03:30", TZ)), "2026-03-28T02:30:00Z")
        self.assertEqual(machine.iso(machine.local_to_utc("2026-03-29 03:30", TZ)), "2026-03-29T01:30:00Z")
        self.assertEqual(machine.iso(machine.local_to_utc("2026-10-25 03:30", TZ)), "2026-10-25T02:30:00Z")
        self.assertEqual(machine.iso(machine.local_to_utc("2026-10-25 02:30", TZ)), "2026-10-25T00:30:00Z")  # ambiguous: first (summer)
        self.assertEqual(machine.iso(machine.local_to_utc("2026-07-01T12:00:00Z", TZ)), "2026-07-01T12:00:00Z")
        self.assertIn("02:30 Uhr", machine.format_local("2026-10-25T01:30:00Z", TZ))
        self.assertIn("02:30 Uhr", machine.format_local("2026-10-25T00:30:00Z", TZ))
        with self.assertRaises(ValueError):
            machine.local_to_utc("morgen früh", TZ)
        with self.assertRaises(ValueError):
            machine.local_to_utc("2026-07-01 12:00", "Mars/Olympus")

    def test_fallback_transitions_match_known_eu_dates(self):
        fallback = machine.EuropeanTz("Europe/Berlin", 1)
        known = {2025: (30, 26), 2026: (29, 25), 2027: (28, 31), 2028: (26, 29), 2029: (25, 28), 2030: (31, 27)}
        for year, (march, october) in known.items():
            start, end = fallback._transitions(year)
            self.assertEqual((start.month, start.day, start.hour), (3, march, 1), year)
            self.assertEqual((end.month, end.day, end.hour), (10, october, 1), year)
            before = datetime(year, 3, march, 0, 59, tzinfo=timezone.utc).astimezone(fallback)
            after = datetime(year, 3, march, 1, 0, tzinfo=timezone.utc).astimezone(fallback)
            self.assertEqual((before.hour, before.minute, after.hour), (1, 59, 3))
            first = datetime(year, 10, october, 0, 30, tzinfo=timezone.utc).astimezone(fallback)
            second = datetime(year, 10, october, 1, 30, tzinfo=timezone.utc).astimezone(fallback)
            self.assertEqual((first.hour, first.fold, second.hour, second.fold), (2, 0, 2, 1))
            self.assertEqual(second.astimezone(timezone.utc).hour, 1)

    def test_fallback_matches_zoneinfo_when_available(self):
        fallback = machine.EuropeanTz("Europe/Berlin", 1)
        try:
            import zoneinfo
            real = zoneinfo.ZoneInfo("Europe/Berlin")
        except Exception:
            self.skipTest("Keine tz-Datenbank auf diesem Host; Fallback wird oben geprüft.")
        moment = datetime(2026, 1, 1, tzinfo=timezone.utc)
        while moment.year == 2026:
            self.assertEqual(moment.astimezone(fallback).replace(tzinfo=None), moment.astimezone(real).replace(tzinfo=None), moment)
            moment += timedelta(minutes=30)
        for wall in (datetime(2026, 3, 29, 2, 30), datetime(2026, 10, 25, 2, 30), datetime(2026, 10, 25, 2, 30, fold=1)):
            self.assertEqual(wall.replace(tzinfo=fallback).astimezone(timezone.utc), wall.replace(tzinfo=real).astimezone(timezone.utc))


class UnitAndValidationTests(unittest.TestCase):
    def objective(self, **raw):
        return machine.normalize_objective(raw)

    def test_unit_conversion(self):
        self.assertEqual(self.objective(metric="on_foot", target_value=5, target_unit="km")["target"], 500_000)
        self.assertEqual(self.objective(metric="walk", target_value="1.000", target_unit="m")["target"], 100_000)
        self.assertEqual(self.objective(metric="elytra", target_value="1,5", target_unit="km")["target"], 150_000)
        self.assertEqual(self.objective(metric="play_time", target_value=2, target_unit="h")["target"], 144_000)
        self.assertEqual(self.objective(metric="play_time", target_value=90, target_unit="Minuten")["target"], 108_000)
        self.assertEqual(self.objective(metric="damage_dealt", target_value=10, target_unit="Herzen")["target"], 200)
        default = self.objective(metric="walk", target_value=50)
        self.assertEqual((default["target_unit"], default["target"]), ("m", 5000))
        self.assertEqual(machine.quantity_text(150_000, "km"), "1,5 km")

    def test_legacy_objective_keeps_raw_meaning(self):
        old = self.objective(type="distance_travel", target=1000)
        self.assertEqual((old["metric"], old["target_unit"], old["target_value"], old["target"]), ("distance_total", "cm", 1000, 1000))
        ticks = self.objective(type="play_time", target=72000)
        self.assertEqual((ticks["target_unit"], ticks["target"]), ("Ticks", 72000))
        jump = self.objective(type="minecraft_stat", material="minecraft:jump", target=5)
        self.assertEqual(jump["metric"], "jumps")

    def test_metrics_list_is_machine_readable_and_countable(self):
        required = {"id", "name", "stat_category", "stat_keys", "internal_unit", "display_unit", "factor", "requires_material"}
        for metric in machine.METRICS:
            self.assertTrue(required <= set(metric), metric["id"])
            self.assertIn(metric["display_unit"], metric["units"])
        ids = {metric["id"] for metric in machine.METRICS}
        for never_counted in ("experience_gain", "world_visit", "biome_visit", "advancement"):
            self.assertNotIn(never_counted, ids)
        schema = json.loads((machine.Path(machine.__file__).with_name("challenges_catalog.schema.json")).read_text(encoding="utf-8"))
        offered = {metric["id"] for metric in machine.METRICS if metric["offered"]}
        self.assertEqual(set(schema["$defs"]["objective"]["properties"]["metric"]["enum"]), offered)
        self.assertEqual(ids - offered, {"external_progress"}, "only the internal metric is hidden from the offer")
        self.assertEqual(set(schema["$defs"]["objective"]["properties"]["unit"]["enum"]), set(machine.UNITS))

    def errors(self, **objective):
        challenge = machine.normalize_challenge({"challenge_id": "x", "name": "Test", "objectives": [objective]})
        return machine.validate_challenge(challenge)["errors"]

    def test_validation_texts(self):
        self.assertIn("Ziel 1 (Steine): Zielwert muss zwischen 1 und 1.000.000 Stück liegen.", self.errors(name="Steine", metric="blocks_mined", material="minecraft:stone", target_value=0, target_unit="Stück"))
        self.assertIn("Ziel 1 (Steine): Zielwert muss zwischen 1 und 1.000.000 Stück liegen.", self.errors(name="Steine", metric="blocks_mined", material="minecraft:stone", target_value=2_000_000, target_unit="Stück"))
        self.assertIn("Ziel 1 (Weit): Zielwert muss zwischen 0,1 und 100.000 km liegen.", self.errors(name="Weit", metric="walk", target_value=0.01, target_unit="km"))
        self.assertIn("Ziel 1 (Brot): Einheit 'km' passt nicht (erlaubt: Stück).", self.errors(name="Brot", metric="items_crafted", material="minecraft:bread", target_value=5, target_unit="km"))
        self.assertIn("Ziel 1 (Steine): Material fehlt (z. B. minecraft:stone).", self.errors(name="Steine", metric="blocks_mined", target_value=5, target_unit="Stück"))
        self.assertTrue(any("wird nicht gezählt" in error and "experience_gain" in error for error in self.errors(name="XP", type="experience_gain", target=5)))
        self.assertTrue(any("Metrik 'teleport' ist unbekannt" in error for error in self.errors(name="T", metric="teleport", target_value=1)))
        challenge = machine.normalize_challenge({"challenge_id": "x", "name": "", "end_mode": "duration", "duration_seconds": 5, "objectives": [{"metric": "walk", "target_value": 1}]})
        errors = machine.validate_challenge(challenge)["errors"]
        self.assertIn("Name: Bitte 1 bis 60 Zeichen angeben (ohne Zeilenumbrüche oder §).", errors)
        self.assertIn("Ende: Dauer muss zwischen 1 Minute und 365 Tagen liegen.", errors)
        result = machine.validate_challenge(challenge)
        self.assertIn("name", result["field_errors"])

    def test_active_objective_id_change_is_blocked_or_carried(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            paths = machine.data_paths(data)
            ids = add_players(paths, ("Alex", UUID_A))
            created = api.create(paths, payload("Laufen", "walk", 100, "m"), T0)
            api.start(paths, created["challenge_id"], T0)
            write_stats(data, UUID_A, custom={"walk_one_cm": 0})
            machine.scheduler_tick(paths, now=T0, data_dir=data, active_world="world")
            write_stats(data, UUID_A, custom={"walk_one_cm": 2500})
            machine.scheduler_tick(paths, now=T0 + timedelta(seconds=10), data_dir=data, active_world="world")
            objective = dict(created["objectives"][0])
            # Same position, same metric, new id -> progress moves along.
            renamed = dict(objective, id="strecke")
            api.update(paths, created["challenge_id"], {"objectives": [renamed]}, T0)
            self.assertEqual(progress_of(paths, created["challenge_id"], ids["Alex"], "strecke"), 2500)
            write_stats(data, UUID_A, custom={"walk_one_cm": 3000})
            machine.scheduler_tick(paths, now=T0 + timedelta(seconds=20), data_dir=data, active_world="world")
            self.assertEqual(progress_of(paths, created["challenge_id"], ids["Alex"], "strecke"), 3000)
            # Different metric under a new id would drop progress -> blocked with a clear message.
            other = {"id": "neu", "name": "Sprung", "metric": "jumps", "target_value": 5, "target_unit": "Stück"}
            with self.assertRaises(ValueError) as ctx:
                api.update(paths, created["challenge_id"], {"objectives": [other]}, T0)
            self.assertIn("hat bereits Fortschritt", str(ctx.exception))
            self.assertEqual(progress_of(paths, created["challenge_id"], ids["Alex"], "strecke"), 3000)


class ExcludeOpsDefaultTests(unittest.TestCase):
    """New challenges let OPs take part; an explicitly stored flag is never overwritten."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))
        (self.data / "ops.json").write_text(json.dumps([{"uuid": UUID_A, "name": "Alex", "level": 4}]), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, now):
        return machine.scheduler_tick(self.paths, now=now, data_dir=self.data, active_world="world", tz_name=TZ)

    def test_new_challenge_without_flag_lets_ops_take_part(self):
        walk = api.create(self.paths, payload("Standard", "walk", 10, "m"), T0)
        self.assertFalse(walk["exclude_ops"])
        api.start(self.paths, walk["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 2000})
        self.tick(T0 + timedelta(seconds=20))
        self.assertEqual(progress_of(self.paths, walk["challenge_id"], self.ids["Alex"]), 1000)

    def test_stored_flag_survives_reload_unchanged(self):
        for stored in (True, False):
            created = api.create(self.paths, payload(f"Gespeichert {stored}", "walk", 10, "m", exclude_ops=stored), T0)
            raw = machine.get_challenge_raw(self.paths, created["challenge_id"])
            self.assertEqual(raw["exclude_ops"], stored)
            again = machine.normalize_challenge(raw, previous=raw)
            self.assertEqual(again["exclude_ops"], stored)
            self.assertEqual(machine.normalize_challenge(raw)["exclude_ops"], stored)


if __name__ == "__main__":
    unittest.main()

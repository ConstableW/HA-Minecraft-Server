#!/usr/bin/env python3
"""Follow-ups from the review of challenge part 1: RCON outage (C1), best-effort titles (C2),
creation without state fields (C3), reserved round-robin bundles (C4), internal metric, byte limit."""
import json
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from challenge_testlib import T0, TZ, UUID_A, UUID_B, FakeServer, add_players, api, machine, payload, rewards, tellraw_json, write_stats

DIAMONDS = {"selection": "fixed", "bundles": [[{"type": "item", "item": "minecraft:diamond", "amount": 2}]]}
ROTATION = {
    "selection": "round_robin",
    "rotation_key": "woche",
    "bundles": [
        [{"type": "item", "item": "minecraft:diamond", "amount": 1}],
        [{"type": "item", "item": "minecraft:emerald", "amount": 2}],
        [{"type": "xp_levels", "levels": 7}],
    ],
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, now, executor=None, **kwargs):
        return machine.scheduler_tick(self.paths, now=now, executor=executor, data_dir=self.data, active_world="world", tz_name=TZ, **kwargs)

    def winner_challenge(self, pool=DIAMONDS, name="Laufen"):
        """Running challenge that Alex has already completed (not yet ended)."""
        created = api.create(self.paths, payload(name, "walk", 100, "m", reward_pool=pool), T0)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 20000})
        self.tick(T0 + timedelta(seconds=20))
        return created["challenge_id"]

    def grants(self):
        return list(machine.load_reward_state(self.paths)["grants"].values())


class FlakyServer(FakeServer):
    """`list` answers (or not); other commands fail with a configurable error."""

    def __init__(self, online=(), list_ok=True, error=None):
        super().__init__(online)
        self.list_ok = list_ok
        self.error = error

    def __call__(self, command):
        self.commands.append(command)
        if command == "list":
            if not self.list_ok:
                raise rewards.RconUnavailable("rcon-cli: connection refused")
            return True, f"There are {len(self.online)} of a max of 20 players online: {', '.join(self.online)}"
        if self.error:
            raise self.error
        return True, ""


class RconOutageTests(Base):
    def test_outage_does_not_burn_attempts_and_recovers(self):
        challenge_id = self.winner_challenge()
        api.end(self.paths, challenge_id, T0 + timedelta(seconds=30))
        down = FlakyServer(online=["Alex"], list_ok=False)
        for step in range(30):  # far more than MAX_GRANT_ATTEMPTS
            result = self.tick(T0 + timedelta(minutes=1, seconds=10 * step), executor=down)
            self.assertFalse(result["rcon_available"])
        self.assertEqual(down.sent(), [], "no server command besides list while RCON is down")
        grant = self.grants()[0]
        self.assertEqual((grant["status"], grant["attempts"]), ("pending", 0))
        up = FlakyServer(online=["Alex"])
        result = self.tick(T0 + timedelta(minutes=10), executor=up)
        self.assertTrue(result["rcon_available"])
        self.assertEqual(self.grants()[0]["status"], "done")
        self.assertEqual(up.sent("give Alex minecraft:diamond 2"), ["give Alex minecraft:diamond 2"])

    def test_outage_is_logged_once_and_recovery_once(self):
        challenge_id = self.winner_challenge()
        api.end(self.paths, challenge_id, T0 + timedelta(seconds=30))
        down = FlakyServer(online=["Alex"], list_ok=False)
        logs = [self.tick(T0 + timedelta(minutes=1, seconds=10 * step), executor=down)["log"] for step in range(5)]
        self.assertEqual(sum(1 for entry in logs for line in entry if "RCON nicht erreichbar" in line), 1)
        recovered = self.tick(T0 + timedelta(minutes=5), executor=FlakyServer(online=["Alex"]))
        self.assertTrue(any("wieder erreichbar" in line for line in recovered["log"]))
        again = self.tick(T0 + timedelta(minutes=6), executor=FlakyServer(online=["Alex"]))
        self.assertFalse(any("wieder erreichbar" in line for line in again["log"]))

    def test_transport_error_during_grant_is_not_an_attempt(self):
        challenge_id = self.winner_challenge()
        api.end(self.paths, challenge_id, T0 + timedelta(seconds=30))
        broken = FlakyServer(online=["Alex"], error=rewards.RconUnavailable("connection refused"))
        results = [self.tick(T0 + timedelta(minutes=1, seconds=10 * step), executor=broken) for step in range(15)]
        self.assertTrue(any("RCON nicht erreichbar" in line for result in results for line in result["log"]))
        self.assertEqual(len(broken.sent("give ")), 15, "one try per tick, the run stops at the first transport error")
        grant = self.grants()[0]
        self.assertEqual((grant["status"], grant["attempts"]), ("pending", 0))
        self.assertIn("RCON nicht erreichbar", grant["last_error"])
        self.tick(T0 + timedelta(minutes=20), executor=FlakyServer(online=["Alex"]))
        self.assertEqual(self.grants()[0]["status"], "done")

    def test_ambiguous_timeout_parks_item_grant_and_retry_needs_confirmation(self):
        challenge_id = self.winner_challenge()
        api.end(self.paths, challenge_id, T0 + timedelta(seconds=30))
        slow = FlakyServer(online=["Alex"], error=rewards.RconAmbiguous("rcon-cli: Zeitüberschreitung"))
        self.tick(T0 + timedelta(minutes=1), executor=slow)
        grant = self.grants()[0]
        self.assertEqual(grant["status"], "needs_review")
        self.tick(T0 + timedelta(minutes=2), executor=FlakyServer(online=["Alex"]))
        self.assertEqual(self.grants()[0]["status"], "needs_review", "never delivered a second time on its own")
        with self.assertRaises(api.ChallengeValidationError):
            api.retry_grant(self.paths, grant["grant_id"])
        api.retry_grant(self.paths, grant["grant_id"], confirm_review=True)
        self.tick(T0 + timedelta(minutes=3), executor=FlakyServer(online=["Alex"]))
        self.assertEqual(self.grants()[0]["status"], "done")

    def test_retry_grant_after_permanent_failure(self):
        challenge_id = self.winner_challenge()
        api.end(self.paths, challenge_id, T0 + timedelta(seconds=30))
        server = FakeServer(online=["Alex"])
        server.fail_substrings.add("give ")
        for step in range(rewards.MAX_GRANT_ATTEMPTS + 2):
            self.tick(T0 + timedelta(minutes=1, seconds=10 * step), executor=server)
        failed = api.list_grants(self.paths, "failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["attempts"], rewards.MAX_GRANT_ATTEMPTS)
        with self.assertRaises(api.ChallengeValidationError):
            api.retry_grant(self.paths, "gibt|es|nicht")
        retried = api.retry_grant(self.paths, failed[0]["grant_id"])
        self.assertEqual((retried["status"], retried["attempts"], retried["retry_count"]), ("pending", 0, 1))
        server.fail_substrings.clear()
        self.tick(T0 + timedelta(minutes=10), executor=server)
        self.assertEqual(api.list_grants(self.paths, "done")[0]["grant_id"], failed[0]["grant_id"])
        with self.assertRaises(api.ChallengeValidationError):
            api.retry_grant(self.paths, failed[0]["grant_id"])

    def test_rcon_cli_errors_are_classified(self):
        env = {"ENABLE_RCON": "TRUE", "RCON_PASSWORD": "secret", "RCON_PORT": "25575"}
        run = machine.rcon_executor_from_env(env)

        def completed(code, out="", err=""):
            return subprocess.CompletedProcess(["rcon-cli"], code, out, err)

        cases = [
            (completed(1, err="dial tcp 127.0.0.1:25575: connect: connection refused"), rewards.RconUnavailable),
            (completed(1, err="Failed to connect to RCON server"), rewards.RconUnavailable),
            (completed(1, err="read tcp 127.0.0.1:1->127.0.0.1:25575: i/o timeout"), rewards.RconAmbiguous),
            (FileNotFoundError("rcon-cli"), rewards.RconUnavailable),
            (subprocess.TimeoutExpired("rcon-cli", 5), rewards.RconAmbiguous),
        ]
        for result, expected in cases:
            with self.subTest(result=repr(result)), patch.object(machine.subprocess, "run", side_effect=[result] if isinstance(result, Exception) else None, return_value=None if isinstance(result, Exception) else result):
                with self.assertRaises(expected):
                    run("list")
        with patch.object(machine.subprocess, "run", return_value=completed(0, out="No player was found")):
            self.assertEqual(run("give Nobody minecraft:diamond 1"), (False, "No player was found"))
        with patch.object(machine.subprocess, "run", return_value=completed(0, out="Gave 1 [Diamond]")):
            self.assertEqual(run("give Alex minecraft:diamond 1"), (True, "Gave 1 [Diamond]"))
        # The classification works through run_command as well (generic exceptions stay ordinary failures).
        self.assertEqual(rewards.run_command_ex(lambda command: (_ for _ in ()).throw(rewards.RconUnavailable("x")), "list")[2], "transport")
        self.assertEqual(rewards.run_command_ex(lambda command: (_ for _ in ()).throw(RuntimeError("x")), "list")[2], "")


class TitleBestEffortTests(Base):
    TITLE = {"selection": "fixed", "bundles": [[{"type": "title", "title": "Wanderkönig"}]]}

    def finish(self):
        challenge_id = self.winner_challenge(self.TITLE, "Titelrennen")
        # The title is also written as the visible rank by the completion path; here only the journal grant matters.
        api.end(self.paths, challenge_id, T0 + timedelta(seconds=30))

    def server(self, failing_prefixes):
        class Server(FakeServer):
            def __call__(inner, command):
                inner.commands.append(command)
                if command == "list":
                    return True, "There are 1 of a max of 20 players online: Alex"
                if any(command.startswith(prefix) for prefix in failing_prefixes):
                    return False, "Unknown or incomplete command"
                return True, ""

        return Server(online=["Alex"])

    def test_missing_luckperms_and_tab_do_not_block_the_title(self):
        self.finish()
        server = self.server(("lp ", "tab "))
        result = self.tick(T0 + timedelta(minutes=1), executor=server)
        grant = [item for item in self.grants() if item["reward"]["type"] == "title"][0]
        self.assertEqual(grant["status"], "done")
        self.assertTrue(grant["partial_errors"])
        self.assertTrue(all(error.startswith(("lp ", "tab ")) for error in grant["partial_errors"]))
        self.assertIn("Teilerfolg", grant["last_error"])
        self.assertTrue(any("Teilerfolg" in line for line in result["log"]))
        self.assertTrue(any(command.startswith("scoreboard players display numberformat Alex haTitle fixed") for command in server.sent()))
        # Every command was tried individually, none was skipped after the first failure.
        self.assertGreaterEqual(len(server.sent("lp ")), 3)
        self.assertTrue(server.sent("scoreboard players set Alex haTitle 0"))

    def test_failing_visible_title_command_is_a_failed_attempt(self):
        self.finish()
        server = self.server(("scoreboard players display",))
        self.tick(T0 + timedelta(minutes=1), executor=server)
        grant = [item for item in self.grants() if item["reward"]["type"] == "title"][0]
        self.assertEqual((grant["status"], grant["attempts"]), ("pending", 1))
        self.assertNotIn("partial_errors", grant)
        self.tick(T0 + timedelta(minutes=2), executor=FakeServer(online=["Alex"]))
        grant = [item for item in self.grants() if item["reward"]["type"] == "title"][0]
        self.assertEqual(grant["status"], "done")
        self.assertEqual(grant["last_error"], "")

    def test_clean_title_has_no_partial_marker(self):
        self.finish()
        self.tick(T0 + timedelta(minutes=1), executor=FakeServer(online=["Alex"]))
        grant = [item for item in self.grants() if item["reward"]["type"] == "title"][0]
        self.assertEqual(grant["status"], "done")
        self.assertNotIn("partial_errors", grant)


class CreationStateTests(Base):
    def test_status_and_state_fields_are_not_taken_over(self):
        for status in ("active", "paused", "completed", "cancelled", "bogus"):
            with self.subTest(status=status):
                with self.assertRaises(api.ChallengeValidationError) as caught:
                    api.create(self.paths, payload(f"Test {status}", "walk", 10, "m", status=status), T0)
                self.assertIn("status", caught.exception.field_errors)
        created = api.create(
            self.paths,
            payload(
                "Mit Altlast", "walk", 10, "m",
                status="draft", started_at="2026-01-01T00:00:00Z", winner_profile_ids=["p1"], winner_profile_id="p1",
                completed_at="2026-01-02T00:00:00Z", reward_bundle_index=2, end_reason="manual", progress={"p1": 5},
            ),
            T0,
        )
        self.assertEqual(created["status"], "draft")
        for key in ("started_at", "winner_profile_ids", "winner_profile_id", "completed_at", "reward_bundle_index", "end_reason"):
            self.assertNotIn(key, created, key)
        self.assertNotIn("progress", created.get("legacy", {}))
        self.assertEqual(machine.load_progress(self.paths)["progress"], {})
        self.assertEqual(api.create(self.paths, payload("Ohne Status", "walk", 10, "m"), T0)["status"], "planned")

    def test_template_creation_checks_status_and_start_only_via_start(self):
        catalog = api.load_catalog()
        with self.assertRaises(api.ChallengeValidationError):
            api.create_from_template(self.paths, "weitwanderer", {"status": "active"}, now=T0, catalog=catalog)
        preview = api.preview(self.paths, template_id="weitwanderer", overrides={"status": "completed"}, now=T0, catalog=catalog)
        self.assertFalse(preview["valid"])
        created = api.create_from_template(self.paths, "weitwanderer", {"status": "draft"}, now=T0, catalog=catalog)
        self.assertEqual(created["status"], "draft")
        self.assertNotIn("started_at", created)
        self.assertEqual([item["status"] for item in machine.load_challenges(self.paths)["challenges"]], ["draft"])
        self.assertEqual(self.tick_started(T0 + timedelta(days=1)), [])
        api.start(self.paths, created["challenge_id"], T0)
        self.assertEqual(machine.get_challenge_raw(self.paths, created["challenge_id"])["status"], "active")

    def tick_started(self, now):
        return machine.scheduler_tick(self.paths, now=now, data_dir=self.data, active_world="world", tz_name=TZ)["started"]

    def test_import_still_creates_drafts(self):
        created = api.create(self.paths, payload("Export", "walk", 10, "m"), T0)
        api.start(self.paths, created["challenge_id"], T0)
        result = api.import_json(self.paths, api.export_json(self.paths), now=T0)
        self.assertEqual(machine.get_challenge_raw(self.paths, result["imported"][0])["status"], "draft")


class RoundRobinReservationTests(Base):
    def create_start(self, name, now, pool=ROTATION):
        created = api.create(self.paths, payload(name, "walk", 100, "m", reward_pool=pool), now)
        api.start(self.paths, created["challenge_id"], now)
        return created["challenge_id"]

    def bundle_of(self, challenge_id):
        return machine.load_reward_state(self.paths)["selections"][challenge_id]["bundle_index"]

    def test_bundle_is_reserved_at_start_and_parallel_challenges_differ(self):
        first = self.create_start("Erste", T0)
        second = self.create_start("Zweite", T0)
        third = self.create_start("Dritte", T0)
        self.assertEqual([self.bundle_of(item) for item in (first, second, third)], [0, 1, 2])
        state = machine.load_reward_state(self.paths)
        self.assertEqual(state["rotation"]["woche"], 3)
        # The text names exactly the reserved bundle, independent of the live counter.
        texts = [machine.reward_text(machine.get_challenge_raw(self.paths, item), state) for item in (first, second, third)]
        self.assertEqual(texts, ["1× Diamant", "2× Smaragd", "7 XP-Level"])
        listed = {item["challenge_id"]: item["reward_text"] for item in api.list_status(self.paths, now=T0, tz_name=TZ)["active"]}
        self.assertEqual(listed[second], "2× Smaragd")

    def test_finishing_in_any_order_grants_the_reserved_bundle(self):
        first = self.create_start("Erste", T0)
        second = self.create_start("Zweite", T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 20000})
        self.tick(T0 + timedelta(seconds=20))
        api.end(self.paths, second, T0 + timedelta(seconds=30))
        api.end(self.paths, first, T0 + timedelta(seconds=40))
        by_challenge = {grant["challenge_id"]: grant["reward"] for grant in self.grants()}
        self.assertEqual(by_challenge[first]["item"], "minecraft:diamond")
        self.assertEqual(by_challenge[second]["item"], "minecraft:emerald")
        self.assertEqual(machine.get_challenge_raw(self.paths, second)["reward_bundle_index"], 1)

    def test_login_message_names_the_reserved_bundle(self):
        self.create_start("Erste", T0)
        second = self.create_start("Zweite", T0)
        server = FakeServer(online=["Alex"])
        self.tick(T0 + timedelta(seconds=10), executor=server)
        messages = [tellraw_json(command)[1] for command in server.sent("tellraw Alex")]
        text = {"".join(part["text"] for part in message) for message in messages}
        self.assertTrue(any("Zweite" in item and "Belohnung: 2× Smaragd" in item for item in text), text)
        self.assertTrue(any("Erste" in item and "Belohnung: 1× Diamant" in item for item in text), text)
        self.assertFalse(any("reihum" in item for item in text))
        self.assertEqual(self.bundle_of(second), 1)

    def test_not_started_challenge_is_described_honestly(self):
        created = api.create(self.paths, payload("Geplant", "walk", 100, "m", reward_pool=ROTATION), T0)
        state = machine.load_reward_state(self.paths)
        text = machine.reward_text(machine.get_challenge_raw(self.paths, created["challenge_id"]), state)
        self.assertEqual(text, "reihum: 1× Diamant / 2× Smaragd / 7 XP-Level")
        self.assertEqual(state["rotation"], {}, "showing the text reserves nothing")
        preview = api.preview(self.paths, payload=payload("Vorschau", "walk", 100, "m", reward_pool=ROTATION), now=T0)
        self.assertIn("reihum", preview["login_preview"])
        self.assertEqual(machine.load_reward_state(self.paths)["rotation"], {})

    def test_reservation_is_returned_when_nothing_was_granted(self):
        first = self.create_start("Erste", T0)
        api.cancel(self.paths, first, T0 + timedelta(seconds=5))
        self.assertNotIn(first, machine.load_reward_state(self.paths)["selections"])
        self.assertEqual(machine.load_reward_state(self.paths)["rotation"]["woche"], 0)
        second = self.create_start("Zweite", T0 + timedelta(seconds=10))
        self.assertEqual(self.bundle_of(second), 0, "cancelled challenge did not use up the first bundle")
        # Ended without any winner: also returned. Deleted while running: also returned.
        api.end(self.paths, second, T0 + timedelta(seconds=20))
        self.assertEqual(machine.load_reward_state(self.paths)["rotation"]["woche"], 0)
        third = self.create_start("Dritte", T0 + timedelta(seconds=30))
        machine.delete_challenge(self.paths, third, allow_active=True)
        self.assertEqual(machine.load_reward_state(self.paths)["rotation"]["woche"], 0)

    def test_released_counter_is_not_rewound_after_someone_else_advanced_it(self):
        first = self.create_start("Erste", T0)
        second = self.create_start("Zweite", T0)
        api.cancel(self.paths, first, T0 + timedelta(seconds=5))
        state = machine.load_reward_state(self.paths)
        self.assertEqual(state["rotation"]["woche"], 2)
        self.assertEqual(self.bundle_of(second), 1)

    def test_running_challenge_from_part_1_gets_its_reservation_in_the_next_tick(self):
        challenge_id = self.create_start("Alt", T0)
        state = machine.load_reward_state(self.paths)
        state["selections"].pop(challenge_id)
        state["rotation"]["woche"] = 5
        machine.save_reward_state(self.paths, state)
        self.tick(T0 + timedelta(seconds=10))
        self.assertEqual(self.bundle_of(challenge_id), 5 % 3)

    def test_shortened_pool_never_leaves_a_dangling_index(self):
        for _ in range(2):
            self.create_start("Fuell", T0)
        challenge_id = self.create_start("Dritte", T0)
        self.assertEqual(self.bundle_of(challenge_id), 2)
        api.update(self.paths, challenge_id, {"reward_pool": {"selection": "round_robin", "rotation_key": "woche", "bundles": [ROTATION["bundles"][0]]}})
        self.assertEqual(rewards.choose_bundle(machine.load_reward_state(self.paths), machine.get_challenge_raw(self.paths, challenge_id)), 0)
        text = machine.reward_text(machine.get_challenge_raw(self.paths, challenge_id), machine.load_reward_state(self.paths))
        self.assertEqual(text, "1× Diamant")


class InternalMetricAndLimitTests(Base):
    def test_external_progress_is_not_offered_but_existing_data_keeps_working(self):
        self.assertNotIn("external_progress", [item["id"] for item in api.metrics()])
        self.assertIn("external_progress", machine.METRICS_BY_ID)
        self.assertFalse(machine.METRICS_BY_ID["external_progress"]["offered"])
        preview = api.preview(self.paths, payload=payload("Manuell", "external_progress", 3, "Stück"), now=T0)
        self.assertTrue(preview["valid"], "stays valid for existing data and tests")
        self.assertTrue(any("nicht automatisch gezählt" in warning for warning in preview["warnings"]), preview["warnings"])
        self.assertFalse(any("nicht automatisch" in warning for warning in api.preview(self.paths, payload=payload("Wandern", "walk", 3, "km"), now=T0)["warnings"]))
        template = next(item for item in api.list_templates() if item["id"] == "weitwanderer")
        self.assertNotIn("external_progress", json.dumps(template))
        # A challenge saved before (old UI / migration) can still be edited and started.
        legacy = machine.save_challenge(
            self.paths,
            {"name": "Altbestand", "description": "alt", "objectives": [{"id": "done", "type": "external_progress", "target": 3}], "end_mode": "manual", "status": "planned"},
        )
        self.assertEqual(legacy["objectives"][0]["metric"], "external_progress")
        updated = api.update(self.paths, legacy["challenge_id"], {"name": "Altbestand neu"}, T0)
        self.assertEqual(updated["name"], "Altbestand neu")
        self.assertEqual(updated["objectives"][0]["metric"], "external_progress")
        api.start(self.paths, legacy["challenge_id"], T0)

    def test_import_limit_counts_bytes_not_characters(self):
        text = "ä" * 600_000  # 600.000 characters, 1.200.000 bytes
        self.assertLess(len(text), api.IMPORT_MAX_BYTES)
        with self.assertRaises(api.ChallengeValidationError) as caught:
            api.import_json(self.paths, text)
        self.assertIn("zu groß", caught.exception.errors[0])
        with self.assertRaises(api.ChallengeValidationError) as caught:
            api.import_json(self.paths, text.encode("utf-8"))
        self.assertIn("zu groß", caught.exception.errors[0])
        with self.assertRaises(api.ChallengeValidationError) as caught:
            api.import_json(self.paths, "a" * 600_000)
        self.assertNotIn("zu groß", caught.exception.errors[0], "ASCII below the limit is checked for format instead")


if __name__ == "__main__":
    unittest.main()

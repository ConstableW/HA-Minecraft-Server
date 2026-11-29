#!/usr/bin/env python3
"""Rewards: fixed command templates, injection defence, rotation, journal, offline catch-up, perk expiry."""
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from challenge_testlib import T0, UUID_A, UUID_B, FakeServer, add_players, api, machine, payload, rewards, tellraw_json, write_stats

ALEX = {"name": "Alex", "uuid": UUID_A, "online": True}


class RewardTemplateTests(unittest.TestCase):
    def commands(self, reward, player=ALEX, context=None):
        return rewards.grant_commands(rewards.normalize_reward(reward), player, context)

    def test_each_reward_template_builds_expected_command(self):
        self.assertEqual(self.commands({"type": "item", "item": "diamond", "amount": 3}), ["give Alex minecraft:diamond 3"])
        self.assertEqual(self.commands({"type": "xp_levels", "levels": 5}), ["xp add Alex 5 levels"])
        self.assertEqual(
            self.commands({"type": "temp_perk", "perk": "fly", "days": 7}),
            ["lp creategroup challenge_fly", "lp group challenge_fly permission set essentials.fly true", f"lp user {UUID_A} parent addtemp challenge_fly 7d replace"],
        )
        self.assertEqual(self.commands({"type": "temp_perk", "perk": "winner_group", "days": 2}), ["lp creategroup challenge_winner", f"lp user {UUID_A} parent addtemp challenge_winner 2d replace"])
        title = self.commands({"type": "title", "title": "Erzbaron"})
        self.assertIn(f"lp user {UUID_A} meta clear prefix", title)
        self.assertIn("scoreboard players set Alex haTitle 0", title)
        fixed = [command for command in title if " fixed " in command][0]
        self.assertEqual(json.loads(fixed.split(" fixed ", 1)[1])["text"], "Erzbaron")
        self.assertEqual(self.commands({"type": "particle_trail", "particle": "flame", "days": 3}), [])
        self.assertEqual(rewards.trail_emit_command("minecraft:flame", ALEX), "execute as Alex at @s run particle minecraft:flame ~ ~0.2 ~ 0.3 0.1 0.3 0.01 8")
        announcement = self.commands({"type": "announcement", "text": "{winner} gewinnt {challenge}"}, context={"challenge_name": "Erz \"Baron\"", "winner_names": ["Alex", "Bea"]})
        target, parts = tellraw_json(announcement[0])
        self.assertEqual(target, "@a")
        self.assertEqual(parts[1]["text"], 'Alex, Bea gewinnt Erz "Baron"')

    def test_uuid_is_used_when_name_is_not_a_valid_java_name(self):
        bedrock = {"name": ".Steve_BE", "uuid": "00000000-0000-0000-0009-01f2a3b4c5d6"}
        self.assertEqual(self.commands({"type": "item", "item": "minecraft:cake", "amount": 1}, bedrock), ["give 00000000-0000-0000-0009-01f2a3b4c5d6 minecraft:cake 1"])

    def test_injection_attempts_are_rejected(self):
        for name in ("Alex Smith", "§aAlex", 'Al"ex', "Alex\nop Bob", "Alex;op", "", "A" * 17, "@a", "Alex‮"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.commands({"type": "item", "item": "minecraft:diamond", "amount": 1}, {"name": name, "uuid": "not-a-uuid"})
                with self.assertRaises(ValueError):
                    self.commands({"type": "temp_perk", "perk": "fly", "days": 1}, {"name": name, "uuid": "x y"})
        bad_rewards = [
            ({"type": "item", "item": "minecraft:tnt", "amount": 1}, "nicht in der Item-Liste"),
            ({"type": "item", "item": "minecraft:diamond 64\nop Bob", "amount": 1}, "nicht in der Item-Liste"),
            ({"type": "item", "item": "minecraft:diamond", "amount": -1}, "Menge muss zwischen 1 und 64"),
            ({"type": "item", "item": "minecraft:diamond", "amount": 65}, "Menge muss zwischen 1 und 64"),
            ({"type": "item", "item": "minecraft:diamond", "amount": "5; op Bob"}, "Menge muss zwischen 1 und 64"),
            ({"type": "item", "item": "minecraft:diamond", "amount": 2.5}, "Menge muss zwischen 1 und 64"),
            ({"type": "xp_levels", "levels": 1000}, "XP-Level müssen zwischen 1 und 100"),
            ({"type": "temp_perk", "perk": "op", "days": 1}, "Vorteil 'op' ist unbekannt"),
            ({"type": "temp_perk", "perk": "fly", "days": 31}, "Dauer muss zwischen 1 und 30"),
            ({"type": "title", "title": 'Kö"nig'}, "Titel muss 1 bis 32 Zeichen"),
            ({"type": "title", "title": "§cRot"}, "Titel muss 1 bis 32 Zeichen"),
            ({"type": "title", "title": "Zeile\nzwei"}, "Titel muss 1 bis 32 Zeichen"),
            ({"type": "particle_trail", "particle": "minecraft:explosion_emitter", "days": 1}, "nicht in der Partikel-Liste"),
            ({"type": "announcement", "text": "Hallo\n/op Bob"}, "ohne Zeilenumbrüche"),
            ({"type": "announcement", "text": "§kGlitch"}, "ohne Zeilenumbrüche"),
            ({"type": "command_template", "template": "op {player}"}, "nicht mehr unterstützt"),
            ({"type": "economy", "amount": 100}, "nicht mehr unterstützt"),
            ({"type": "recipe", "recipe": "x"}, "nicht mehr unterstützt"),
            ({"type": "run_anything"}, "ist unbekannt"),
        ]
        for reward, expected in bad_rewards:
            with self.subTest(reward=reward):
                errors = rewards.validate_reward(rewards.normalize_reward(reward))
                self.assertTrue(errors and any(expected in error for error in errors), errors)
                with self.assertRaises(ValueError):
                    rewards.grant_commands(rewards.normalize_reward(reward), ALEX)

    def test_executor_never_receives_line_breaks(self):
        server = FakeServer()
        ok, message = rewards.run_command(server, "say a\nop Bob")
        self.assertFalse(ok)
        self.assertEqual(server.commands, [])

    def test_text_values_are_json_encoded_in_login_message(self):
        challenge = machine.normalize_challenge({"challenge_id": "x", "name": 'A"}]', "objectives": [{"metric": "walk", "target_value": 5}]})
        command = machine.login_message_command(challenge, ALEX)
        target, parts = tellraw_json(command)
        self.assertEqual(parts[1]["text"], 'A"}]')


class RewardFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))

    def tearDown(self):
        self.tmp.cleanup()

    def finished(self, pool, winners=None, name="Runde", winner_mode="first_completion"):
        created = api.create(self.paths, payload(name, "external_progress", 1, "Stück", reward_pool=pool, winner_mode=winner_mode), T0)
        api.start(self.paths, created["challenge_id"], T0)
        for index, profile in enumerate(winners if winners is not None else ["Alex"]):
            machine.record_progress_event(
                self.paths,
                {"event_id": f"{created['challenge_id']}-{profile}", "challenge_id": created["challenge_id"], "profile_id": self.ids[profile], "objective_id": "ziel", "amount": 1},
                now=T0 + timedelta(seconds=index + 1),
            )
        api.end(self.paths, created["challenge_id"], T0 + timedelta(minutes=1))
        return created["challenge_id"]

    def test_rotation_fixed_and_round_robin_persist(self):
        bundles = [[{"type": "xp_levels", "levels": level}] for level in (1, 2, 3)]
        rr = {"selection": "round_robin", "rotation_key": "woche", "bundles": bundles}
        chosen = []
        for round_number in range(4):
            challenge_id = self.finished(rr, name=f"RR {round_number}")
            chosen.append(machine.get_challenge_raw(self.paths, challenge_id)["reward_bundle_index"])
        self.assertEqual(chosen, [0, 1, 2, 0])
        self.assertEqual(machine.load_reward_state(self.paths)["rotation"]["woche"], 4)
        fixed = {"selection": "fixed", "bundles": bundles}
        self.assertEqual(machine.get_challenge_raw(self.paths, self.finished(fixed, name="Fix 1"))["reward_bundle_index"], 0)
        self.assertEqual(machine.get_challenge_raw(self.paths, self.finished(fixed, name="Fix 2"))["reward_bundle_index"], 0)

    def test_journal_is_idempotent_across_restarts(self):
        challenge_id = self.finished({"selection": "fixed", "bundles": [[{"type": "item", "item": "minecraft:diamond", "amount": 2}]]})
        state = machine.load_reward_state(self.paths)
        challenge = machine.get_challenge_raw(self.paths, challenge_id)
        self.assertEqual(rewards.queue_grants(state, challenge, [{"profile_id": self.ids["Alex"], "display_name": "Alex"}], T0), [])
        # Ending again is a no-op.
        machine.finish_challenge(self.paths, challenge_id, now=T0 + timedelta(minutes=2))
        self.assertEqual(len(machine.load_reward_state(self.paths)["grants"]), 1)
        server = FakeServer(online=["Alex"])
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=3), executor=server)
        machine._MIGRATION_CHECKED.clear()  # simulated restart
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=4), executor=server)
        self.assertEqual(server.sent("give "), ["give Alex minecraft:diamond 2"])

    def test_interrupted_grant_is_parked_not_repeated(self):
        self.finished({"selection": "fixed", "bundles": [[{"type": "item", "item": "minecraft:diamond", "amount": 2}]]})
        state = machine.load_reward_state(self.paths)
        grant = next(iter(state["grants"].values()))
        grant["status"] = "in_progress"  # process died while executing
        machine.save_reward_state(self.paths, state)
        server = FakeServer(online=["Alex"])
        result = machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=3), executor=server)
        self.assertEqual(server.sent("give "), [])
        self.assertEqual(next(iter(machine.load_reward_state(self.paths)["grants"].values()))["status"], "needs_review")
        self.assertTrue(any("manuell prüfen" in line for line in result["log"]))

    def test_offline_winner_gets_reward_on_next_login(self):
        self.finished({"selection": "fixed", "bundles": [[{"type": "item", "item": "minecraft:emerald", "amount": 5}, {"type": "announcement", "text": "{winner} gewinnt"}]]})
        server = FakeServer(online=["Bea"])
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=2), executor=server)
        self.assertEqual(server.sent("give "), [])
        self.assertEqual(len(server.sent("tellraw @a ")), 1, "announcement does not wait for the winner")
        server.online = ["Bea", "Alex"]
        machine.scheduler_tick(self.paths, now=T0 + timedelta(hours=5), executor=server)
        machine.scheduler_tick(self.paths, now=T0 + timedelta(hours=6), executor=server)
        self.assertEqual(server.sent("give "), ["give Alex minecraft:emerald 5"])
        self.assertEqual(len(server.sent("tellraw @a ")), 1)

    def test_failed_command_is_retried(self):
        self.finished({"selection": "fixed", "bundles": [[{"type": "xp_levels", "levels": 3}]]})
        server = FakeServer(online=["Alex"])
        server.fail_substrings = {"xp add"}
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=2), executor=server)
        server.fail_substrings = set()
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=3), executor=server)
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=4), executor=server)
        self.assertEqual(server.sent("xp add"), ["xp add Alex 3 levels", "xp add Alex 3 levels"])
        self.assertEqual(next(iter(machine.load_reward_state(self.paths)["grants"].values()))["status"], "done")

    def test_perk_expiry_and_extension(self):
        fly = {"selection": "fixed", "bundles": [[{"type": "temp_perk", "perk": "fly", "days": 7}]]}
        self.finished(fly, name="Fly 1")
        server = FakeServer(online=[])
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=2), executor=server)
        self.assertIn(f"lp user {UUID_A} parent addtemp challenge_fly 7d replace", server.sent("lp user"), "LuckPerms works for offline players")
        perk = machine.load_reward_state(self.paths)["perks"][f"{self.ids['Alex']}|fly"]
        self.assertEqual(perk["expires_at"], machine.iso(T0 + timedelta(minutes=2, days=7)))
        machine.scheduler_tick(self.paths, now=T0 + timedelta(days=6), executor=server)
        self.assertEqual(server.sent("lp user 11111111-1111-4111-8111-111111111111 parent removetemp"), [])
        machine.scheduler_tick(self.paths, now=T0 + timedelta(days=7, minutes=2), executor=server)
        self.assertEqual(server.sent(f"lp user {UUID_A} parent removetemp"), [f"lp user {UUID_A} parent removetemp challenge_fly"])
        self.assertEqual(machine.load_reward_state(self.paths)["perks"][f"{self.ids['Alex']}|fly"]["status"], "expired")
        machine.scheduler_tick(self.paths, now=T0 + timedelta(days=8), executor=server)
        self.assertEqual(len(server.sent(f"lp user {UUID_A} parent removetemp")), 1)

    def test_second_perk_win_extends_duration(self):
        fly = {"selection": "fixed", "bundles": [[{"type": "temp_perk", "perk": "fly", "days": 2}]]}
        self.finished(fly, name="Fly A")
        server = FakeServer(online=[])
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=1), executor=server)
        self.finished(fly, name="Fly B")
        machine.scheduler_tick(self.paths, now=T0 + timedelta(days=1, minutes=1), executor=server)
        self.assertIn(f"lp user {UUID_A} parent addtemp challenge_fly 3d replace", server.sent("lp user"))

    def test_particle_trail_runs_only_while_active_and_online(self):
        self.finished({"selection": "fixed", "bundles": [[{"type": "particle_trail", "particle": "minecraft:heart", "days": 1}]]})
        server = FakeServer(online=["Alex"])
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=2), executor=server)
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=3), executor=server)
        self.assertEqual(len(server.sent("execute as Alex at @s run particle minecraft:heart")), 2)
        server.online = []
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=4), executor=server)
        server.online = ["Alex"]
        machine.scheduler_tick(self.paths, now=T0 + timedelta(days=2), executor=server)
        self.assertEqual(len(server.sent("execute as Alex")), 2)

    def test_multiple_winners_each_get_rewards(self):
        self.finished(
            {"selection": "fixed", "bundles": [[{"type": "item", "item": "minecraft:cookie", "amount": 3}, {"type": "title", "title": "Kekskoenig"}]]},
            winners=["Alex", "Bea"],
            winner_mode="individual_completion",
        )
        server = FakeServer(online=["Alex", "Bea"])
        machine.scheduler_tick(self.paths, now=T0 + timedelta(minutes=2), executor=server)
        self.assertEqual(sorted(server.sent("give ")), ["give Alex minecraft:cookie 3", "give Bea minecraft:cookie 3"])
        titles = machine.load_titles(self.paths)
        self.assertEqual(titles["holders"]["Kekskoenig"], [self.ids["Alex"], self.ids["Bea"]])
        self.assertTrue(all(profile["current_title"] == "Kekskoenig" for profile in machine.load_profiles(self.paths)["profiles"]))

    def test_cancel_gives_no_rewards(self):
        created = api.create(self.paths, payload("Abbruch", "external_progress", 1, "Stück"), T0)
        api.start(self.paths, created["challenge_id"], T0)
        machine.record_progress_event(self.paths, {"event_id": "e1", "challenge_id": created["challenge_id"], "profile_id": self.ids["Alex"], "objective_id": "ziel", "amount": 1})
        cancelled = api.cancel(self.paths, created["challenge_id"], T0 + timedelta(minutes=1))
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["winner_profile_ids"], [])
        self.assertEqual(machine.load_reward_state(self.paths)["grants"], {})


if __name__ == "__main__":
    unittest.main()

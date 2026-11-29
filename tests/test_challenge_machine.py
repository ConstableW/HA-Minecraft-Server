#!/usr/bin/env python3
import importlib.util
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft" / "challenge_machine.py"


def load_module():
    spec = importlib.util.spec_from_file_location("challenge_machine", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


challenge = load_module()


class ChallengeMachineTests(unittest.TestCase):
    def test_profiles_link_and_unlink_accounts_without_losing_account_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            overview = challenge.overview(
                paths,
                [
                    {"platform": "java", "uuid": "java-uuid", "name": "Steve123"},
                    {"platform": "bedrock", "uuid": "bedrock-uuid", "name": ".BedrockSpieler", "display_name": "BedrockSpieler"},
                ],
            )
            self.assertEqual(overview["profile_count"], 2)
            account_keys = [
                account["key"]
                for profile in overview["profiles"]
                for account in profile["accounts"]
            ]
            linked = challenge.link_accounts(paths, account_keys, "Steve123")
            self.assertEqual(linked["display_name"], "Steve123")
            self.assertEqual(len(linked["accounts"]), 2)
            split = challenge.unlink_account(paths, account_keys[1])
            self.assertEqual(len(split["accounts"]), 1)
            after = challenge.overview(paths)
            self.assertEqual(after["profile_count"], 2)

    def test_challenge_lifecycle_deduplicates_events_and_rotates_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            overview = challenge.overview(paths, [{"platform": "java", "uuid": "uuid-nacho", "name": "NachoLoco"}])
            profile_id = overview["profiles"][0]["profile_id"]
            saved = challenge.save_challenge(
                paths,
                {
                    "name": "Minenwoche",
                    "description": "Baue Stone ab",
                    "participant_mode": "all_known",
                    "winner_mode": "first_completion",
                    "title": "Minenkoenig",
                    "objectives": [{"id": "mine_stone", "type": "block_break", "material": "minecraft:stone", "target": 2}],
                },
            )
            validation = challenge.validate_challenge(saved, overview["profiles"], [])
            self.assertTrue(validation["valid"])
            challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            first = challenge.record_progress_event(
                paths,
                {
                    "event_id": "event-1",
                    "challenge_id": saved["challenge_id"],
                    "profile_id": profile_id,
                    "objective_id": "mine_stone",
                    "amount": 1,
                    "source": "test",
                },
            )
            duplicate = challenge.record_progress_event(
                paths,
                {
                    "event_id": "event-1",
                    "challenge_id": saved["challenge_id"],
                    "profile_id": profile_id,
                    "objective_id": "mine_stone",
                    "amount": 1,
                    "source": "test",
                },
            )
            self.assertTrue(first["recorded"])
            self.assertTrue(duplicate["duplicate"])
            challenge.record_progress_event(
                paths,
                {
                    "event_id": "event-2",
                    "challenge_id": saved["challenge_id"],
                    "profile_id": profile_id,
                    "objective_id": "mine_stone",
                    "amount": 1,
                    "source": "test",
                },
            )
            completed = challenge.complete_challenge(paths, saved["challenge_id"])
            self.assertEqual(completed["winner_profile_id"], profile_id)
            titles = challenge.load_titles(paths)
            self.assertEqual(titles["titles"]["Minenkoenig"], profile_id)
            profiles = challenge.load_profiles(paths)["profiles"]
            self.assertEqual(profiles[0]["current_title"], "Minenkoenig")

    def test_invalid_highest_value_without_ranking_target_is_rejected(self):
        payload = challenge.normalize_challenge(
            {
                "name": "Punkte",
                "participant_mode": "all_known",
                "winner_mode": "highest_value_at_end",
                "ranking_objective_id": "",
                "objectives": [],
            }
        )
        payload["ranking_objective_id"] = ""
        result = challenge.validate_challenge(payload, [], [])
        self.assertFalse(result["valid"])

    def test_first_completion_winner_logic_with_manual_end_does_not_auto_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            overview = challenge.overview(paths, [{"platform": "java", "uuid": "uuid-nacho", "name": "NachoLoco"}])
            profile_id = overview["profiles"][0]["profile_id"]
            saved = challenge.save_challenge(
                paths,
                {
                    "name": "Spasswoche",
                    "description": "Alles schaffen",
                    "participant_mode": "all_known",
                    "winner_mode": "first_completion",
                    "end_mode": "manual",
                    "objectives": [
                        {"id": "walk", "type": "external_progress", "target": 1},
                        {"id": "collect", "type": "external_progress", "target": 1},
                    ],
                },
            )
            challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            challenge.record_progress_event(
                paths,
                {
                    "event_id": "walk",
                    "challenge_id": saved["challenge_id"],
                    "profile_id": profile_id,
                    "objective_id": "walk",
                    "amount": 1,
                },
            )
            result = challenge.record_progress_event(
                paths,
                {
                    "event_id": "collect",
                    "challenge_id": saved["challenge_id"],
                    "profile_id": profile_id,
                    "objective_id": "collect",
                    "amount": 1,
                },
            )
            self.assertNotIn("challenge_completed", result)
            active = challenge.get_challenge(paths, saved["challenge_id"])
            self.assertEqual(active["status"], "active")
            self.assertEqual(active["winner_profile_id"], profile_id)
            completed = challenge.complete_challenge(paths, saved["challenge_id"])
            self.assertEqual(completed["status"], "completed")
            titles = challenge.load_titles(paths)
            self.assertEqual(titles["titles"]["Spasswoche"], profile_id)
            profile = challenge.load_profiles(paths)["profiles"][0]
            self.assertEqual(profile["current_title"], "Spasswoche")

    def test_first_completion_end_mode_auto_completes_and_uses_challenge_name_as_title_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            overview = challenge.overview(paths, [{"platform": "java", "uuid": "uuid-nacho", "name": "NachoLoco"}])
            profile_id = overview["profiles"][0]["profile_id"]
            saved = challenge.save_challenge(
                paths,
                {
                    "name": "Auto",
                    "description": "Alles schaffen",
                    "participant_mode": "all_known",
                    "winner_mode": "first_completion",
                    "end_mode": "first_completion",
                    "objectives": [{"id": "collect", "type": "external_progress", "target": 1}],
                },
            )
            challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            result = challenge.record_progress_event(
                paths,
                {
                    "event_id": "collect",
                    "challenge_id": saved["challenge_id"],
                    "profile_id": profile_id,
                    "objective_id": "collect",
                    "amount": 1,
                },
            )
            self.assertIn("challenge_completed", result)
            completed = challenge.get_challenge(paths, saved["challenge_id"])
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(challenge.load_titles(paths)["titles"]["Auto"], profile_id)
            summary = challenge.completion_summary(paths, saved["challenge_id"])
            self.assertEqual(summary["winner_name"], "NachoLoco")
            self.assertEqual(summary["title"], "Auto")
            commands = challenge.completion_luckperms_commands(paths, saved["challenge_id"])
            self.assertIn("lp user uuid-nacho parent add challenge_winner", commands)
            self.assertIn("lp user uuid-nacho parent addtemp challenge_fly 7d", commands)
            self.assertIn("lp user uuid-nacho meta clear prefix", commands)
            self.assertIn("lp user uuid-nacho meta clear suffix", commands)
            self.assertIn("lp user uuid-nacho meta unset challenge_title", commands)
            self.assertIn("team leave NachoLoco", commands)
            self.assertIn('tab player NachoLoco tagsuffix ""', commands)
            self.assertIn("scoreboard objectives setdisplay below_name haTitle", commands)
            self.assertIn("scoreboard players set NachoLoco haTitle 0", commands)
            self.assertTrue(any(command.startswith("scoreboard players display numberformat NachoLoco haTitle fixed ") and "Auto" in command for command in commands))

    def test_visible_title_commands_use_luckperms_suffix_and_tab_belowname(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            overview = challenge.overview(paths, [{"platform": "java", "uuid": "uuid-nacho", "name": "NachoLoco"}])
            profile_id = overview["profiles"][0]["profile_id"]
            commands = challenge.visible_title_commands(paths, profile_id, "FoodWalker")
            self.assertIn("lp user uuid-nacho meta clear prefix", commands)
            self.assertIn("lp user uuid-nacho meta clear suffix", commands)
            self.assertIn("lp user uuid-nacho meta unset challenge_title", commands)
            self.assertIn("team leave NachoLoco", commands)
            self.assertTrue(any(command.startswith("team remove ") for command in commands))
            self.assertIn('tab player NachoLoco tagprefix ""', commands)
            self.assertIn('tab player NachoLoco tagsuffix ""', commands)
            self.assertIn("scoreboard objectives setdisplay below_name haTitle", commands)
            self.assertIn("scoreboard players set NachoLoco haTitle 0", commands)
            self.assertTrue(any(command.startswith("scoreboard players display numberformat NachoLoco haTitle fixed ") and "FoodWalker" in command for command in commands))

    def test_overview_repairs_missing_title_for_completed_challenge(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            overview = challenge.overview(paths, [{"platform": "java", "uuid": "uuid-nacho", "name": "NachoLoco"}])
            profile_id = overview["profiles"][0]["profile_id"]
            saved = challenge.save_challenge(
                paths,
                {
                    "name": "Altlast",
                    "description": "Schon fertig",
                    "participant_mode": "all_known",
                    "winner_mode": "first_completion",
                    "status": "completed",
                    "winner_profile_id": profile_id,
                    "winner_profile_ids": [profile_id],
                    "objectives": [{"id": "done", "type": "external_progress", "target": 1}],
                },
            )
            self.assertEqual(saved["status"], "completed")
            self.assertEqual(challenge.load_profiles(paths)["profiles"][0].get("current_title"), "")
            challenge.overview(paths)
            self.assertEqual(challenge.load_titles(paths)["titles"]["Altlast"], profile_id)
            self.assertEqual(challenge.load_profiles(paths)["profiles"][0].get("current_title"), "Altlast")

    def test_active_challenge_can_be_edited_deactivated_and_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            overview = challenge.overview(paths, [{"platform": "java", "uuid": "uuid-nacho", "name": "NachoLoco"}])
            saved = challenge.save_challenge(
                paths,
                {
                    "name": "Live",
                    "description": "Live edit",
                    "participant_mode": "all_known",
                    "objectives": [{"id": "one", "type": "external_progress", "target": 1}],
                },
            )
            challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            edited = dict(saved)
            edited["status"] = "active"
            edited["objectives"] = [
                {"id": "one", "type": "external_progress", "target": 2},
                {"id": "two", "type": "external_progress", "target": 3},
            ]
            challenge.save_challenge(paths, edited)
            active_progress = challenge.load_progress(paths)["progress"][saved["challenge_id"]]
            first_profile_progress = next(iter(active_progress.values()))["progress"]
            self.assertEqual(first_profile_progress["one"]["target"], 2)
            self.assertIn("two", first_profile_progress)
            deactivated = challenge.deactivate_challenge(paths, saved["challenge_id"])
            self.assertEqual(deactivated["status"], "planned")
            self.assertNotIn(saved["challenge_id"], challenge.load_progress(paths)["progress"])
            challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            deleted = challenge.delete_challenge(paths, saved["challenge_id"], allow_active=True)
            self.assertEqual(deleted["challenge_id"], saved["challenge_id"])
            self.assertIsNone(challenge.get_challenge(paths, saved["challenge_id"]))

    def test_collects_supported_objectives_from_minecraft_stats_deltas(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            paths = challenge.data_paths(data)
            uuid = "472ff97b-2cd3-4e38-96f8-c736f7e31e7b"
            overview = challenge.overview(paths, [{"platform": "java", "uuid": uuid, "name": "NachoLoco"}])
            profile_id = overview["profiles"][0]["profile_id"]
            saved = challenge.save_challenge(
                paths,
                {
                    "name": "Stats",
                    "description": "Stats delta",
                    "participant_mode": "all_known",
                    "objectives": [
                        {"id": "wegstrecke", "type": "distance_travel", "target": 10000},
                        {"id": "collect_stones", "type": "item_collect", "material": "minecraft:stone", "target": 100},
                        {"id": "kill_skeletons", "type": "mob_kill", "material": "minecraft:skeleton", "target": 100},
                    ],
                },
            )
            challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            stats_dir = data / "Locotopia" / "stats"
            stats_dir.mkdir(parents=True)
            stat_file = stats_dir / f"{uuid}.json"
            stat_file.write_text(
                '{"stats":{"minecraft:custom":{"minecraft:walk_one_cm":1000},"minecraft:picked_up":{"minecraft:stone":1},"minecraft:killed":{"minecraft:skeleton":2}}}',
                encoding="utf-8",
            )
            first = challenge.collect_stats_progress(paths, data, "Locotopia")
            self.assertEqual(first["recorded"], 0)
            stat_file.write_text(
                '{"stats":{"minecraft:custom":{"minecraft:walk_one_cm":1500},"minecraft:picked_up":{"minecraft:stone":4},"minecraft:killed":{"minecraft:skeleton":3}}}',
                encoding="utf-8",
            )
            second = challenge.collect_stats_progress(paths, data, "Locotopia")
            self.assertEqual(second["recorded"], 3)
            progress = challenge.load_progress(paths)["progress"][saved["challenge_id"]][profile_id]["progress"]
            self.assertEqual(progress["wegstrecke"]["current"], 500)
            self.assertEqual(progress["collect_stones"]["current"], 3)
            self.assertEqual(progress["kill_skeletons"]["current"], 1)

    def test_manual_challenge_progress_resumes_after_completed_profile_target_increase(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            paths = challenge.data_paths(data)
            uuid = "uuid-nacho"
            overview = challenge.overview(paths, [{"platform": "java", "uuid": uuid, "name": "NachoLoco"}])
            profile_id = overview["profiles"][0]["profile_id"]
            saved = challenge.save_challenge(
                paths,
                {
                    "name": "Walk",
                    "description": "Weiterlaufen",
                    "participant_mode": "all_known",
                    "winner_mode": "first_completion",
                    "end_mode": "manual",
                    "objectives": [{"id": "walk", "type": "distance_travel", "target": 10}],
                },
            )
            challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            stats_dir = data / "Locotopia" / "stats"
            stats_dir.mkdir(parents=True)
            stat_file = stats_dir / f"{uuid}.json"
            stat_file.write_text('{"stats":{"minecraft:custom":{"minecraft:walk_one_cm":100}}}', encoding="utf-8")
            challenge.collect_stats_progress(paths, data, "Locotopia")
            stat_file.write_text('{"stats":{"minecraft:custom":{"minecraft:walk_one_cm":120}}}', encoding="utf-8")
            challenge.collect_stats_progress(paths, data, "Locotopia")
            row = challenge.load_progress(paths)["progress"][saved["challenge_id"]][profile_id]
            self.assertEqual(row["status"], "completed")
            edited = challenge.get_challenge(paths, saved["challenge_id"])
            edited["objectives"][0]["target"] = 40
            challenge.save_challenge(paths, edited)
            row = challenge.load_progress(paths)["progress"][saved["challenge_id"]][profile_id]
            self.assertEqual(row["status"], "active")
            stat_file.write_text('{"stats":{"minecraft:custom":{"minecraft:walk_one_cm":150}}}', encoding="utf-8")
            result = challenge.collect_stats_progress(paths, data, "Locotopia")
            self.assertEqual(result["recorded"], 1)
            row = challenge.load_progress(paths)["progress"][saved["challenge_id"]][profile_id]
            self.assertEqual(row["progress"]["walk"]["current"], 40)


if __name__ == "__main__":
    unittest.main()

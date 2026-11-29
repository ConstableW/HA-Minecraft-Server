#!/usr/bin/env python3
"""Challenge catalog: every template and package loads, validates and plays through (create -> start -> count -> end -> reward)."""
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from challenge_testlib import LIB, T0, TZ, UUID_A, UUID_B, FakeServer, add_players, api, machine, rewards

CATALOG_FILE = LIB / "challenges_catalog.json"
CATEGORIES = {"sammeln", "laufen", "kampf", "bauen", "entdecken", "ueberleben", "zeit"}
MIN_TEMPLATES = 24


def write_stats_for(data_dir, uuid, challenge, fraction):
    """Write a vanilla stats file in which the player reached `fraction` of every objective of the challenge."""
    stats = {}
    for objective in challenge["objectives"]:
        metric = machine.METRICS_BY_ID[objective["metric"]]
        amount = int(objective["target"] * fraction)
        category = stats.setdefault(metric["stat_category"], {})
        if metric["requires_material"]:
            category[objective["material"]] = amount
        else:
            category[metric["stat_keys"][0]] = amount
    folder = Path(data_dir) / "world" / "stats"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{uuid}.json").write_text(json.dumps({"stats": stats, "DataVersion": 3955}), encoding="utf-8")


class CatalogContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
        cls.catalog = api.load_catalog()

    def test_schema_valid_and_everything_loads(self):
        self.assertEqual(api.schema_errors(self.data), [])
        self.assertEqual(self.catalog["errors"], [])
        self.assertGreaterEqual(len(self.catalog["templates"]), MIN_TEMPLATES)
        self.assertEqual(len(self.catalog["templates"]), len(self.data["templates"]))
        self.assertEqual(len(self.catalog["packages"]), len(self.data["packages"]))

    def test_mix_of_categories_difficulties_and_durations(self):
        templates = self.data["templates"]
        self.assertEqual({item["category"] for item in templates}, CATEGORIES)
        self.assertEqual({item["difficulty"] for item in templates}, {"leicht", "mittel", "schwer"})
        durations = {api.duration_seconds(item["recommended_duration"]) for item in templates}
        self.assertIn(86400, durations, "Tag")
        self.assertIn(2 * 86400 + 12 * 3600, durations, "Wochenende")
        self.assertIn(7 * 86400, durations, "Woche")
        self.assertEqual(len({item["id"] for item in templates}), len(templates))
        self.assertEqual(len({item["name"] for item in templates}), len(templates))

    def test_only_counted_metrics_and_human_units(self):
        offered = {metric["id"] for metric in api.metrics()}
        self.assertNotIn("external_progress", offered)
        self.assertNotIn("external_progress", json.dumps(self.data))
        for template in self.data["templates"]:
            for objective in template["objectives"]:
                with self.subTest(template=template["id"], objective=objective["id"]):
                    metric = machine.METRICS_BY_ID[objective["metric"]]
                    self.assertTrue(metric["offered"])
                    self.assertEqual(metric["source"], "stats")
                    self.assertIn(objective["unit"], metric["units"])
                    # Human units only: raw cm/Ticks/Rohwert are not used in the catalog.
                    self.assertNotIn(objective["unit"], {"cm", "Ticks", "Rohwert", "Schadenspunkte"})
                    self.assertEqual(bool(objective.get("material")), metric["requires_material"])

    def test_rewards_are_whitelisted_moderate_and_rotate(self):
        for template in self.data["templates"]:
            with self.subTest(template=template["id"]):
                pool = template["rewards"]
                self.assertEqual(pool["selection"], "round_robin")
                self.assertEqual(pool["rotation_key"], template["id"])
                self.assertGreaterEqual(len(pool["pool"]), 2)
                for bundle in pool["pool"]:
                    self.assertTrue(any(reward["type"] == "announcement" for reward in bundle) or len(bundle) >= 2)
                    kinds = [reward["type"] for reward in bundle]
                    self.assertLessEqual(kinds.count("title"), 1)
                    for reward in bundle:
                        normalized = rewards.normalize_reward(reward)
                        self.assertEqual(rewards.validate_reward(normalized), [], reward)
                        if reward["type"] == "item":
                            self.assertNotIn(reward["item"], {"minecraft:netherite_scrap", "minecraft:shulker_shell", "minecraft:diamond_pickaxe", "minecraft:diamond_sword"})
                            if reward["item"] == "minecraft:diamond":
                                self.assertLessEqual(reward["amount"], 3)
                            if reward["item"] == "minecraft:totem_of_undying":
                                self.assertEqual(reward["amount"], 1)
                            if reward["item"] == "minecraft:emerald":
                                self.assertLessEqual(reward["amount"], 16)
                        if reward["type"] == "xp_levels":
                            self.assertLessEqual(reward["levels"], 25)
                        if reward["type"] == "temp_perk":
                            self.assertEqual(reward["perk"], "fly")
                            self.assertLessEqual(reward["days"], 7)
                        if reward["type"] == "particle_trail":
                            self.assertLessEqual(reward["days"], 7)
        totems = [
            reward
            for template in self.data["templates"]
            for bundle in template["rewards"]["pool"]
            for reward in bundle
            if reward.get("item") == "minecraft:totem_of_undying"
        ]
        self.assertLessEqual(len(totems), 1)

    def test_packages_cover_weekend_holiday_and_rotation(self):
        packages = {item["id"]: item for item in self.data["packages"]}
        self.assertTrue({"wochenende", "ferienwoche", "dauerrotation"} <= set(packages))
        self.assertEqual(len(packages["wochenende"]["templates"]), 3)
        self.assertTrue(4 <= len(packages["ferienwoche"]["templates"]) <= 6)
        self.assertEqual(api.duration_seconds(packages["dauerrotation"]["duration"]), 86400)
        used = {item["template_id"] for package in packages.values() for item in package["templates"]}
        self.assertTrue(used <= {item["id"] for item in self.data["templates"]})


class TemplatePlaythroughTests(unittest.TestCase):
    """Every template: preview -> create -> start -> count -> end -> winner -> reward delivered."""

    @classmethod
    def setUpClass(cls):
        cls.catalog = api.load_catalog()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, now, executor=None):
        return machine.scheduler_tick(self.paths, now=now, executor=executor, data_dir=self.data, active_world="world", tz_name=TZ)

    def play(self, template_id):
        template = self.catalog["templates"][template_id]
        preview = api.preview(self.paths, template_id=template_id, now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertTrue(preview["valid"], preview["errors"])
        self.assertIn(template["name"], preview["summary"])
        self.assertFalse(preview["warnings"], preview["warnings"])
        self.assertEqual(machine.load_challenges(self.paths)["challenges"], [], "preview saves nothing")
        created = api.create_from_template(self.paths, template_id, now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertEqual(created["status"], "planned")
        self.assertEqual(created["template_id"], template_id)
        challenge_id = created["challenge_id"]
        api.start(self.paths, challenge_id, T0)
        started = machine.get_challenge_raw(self.paths, challenge_id)
        duration = api.duration_seconds(template["recommended_duration"])
        self.assertEqual(started["end_at"], machine.iso(T0 + timedelta(seconds=duration)))
        self.assertIsInstance(machine.load_reward_state(self.paths)["selections"][challenge_id]["bundle_index"], int)
        for uuid in (UUID_A, UUID_B):
            write_stats_for(self.data, uuid, started, 0)
        self.tick(T0 + timedelta(seconds=10))  # baseline
        write_stats_for(self.data, UUID_A, started, 1)
        write_stats_for(self.data, UUID_B, started, 0.5)
        self.tick(T0 + timedelta(seconds=20))
        server = FakeServer(online=["Alex", "Bea"])
        end = T0 + timedelta(seconds=duration + 60)
        result = self.tick(end, executor=server)
        self.assertEqual([item["challenge_id"] for item in result["ended"]], [challenge_id])
        finished = machine.get_challenge_raw(self.paths, challenge_id)
        self.assertEqual(finished["status"], "completed", template_id)
        self.assertEqual(finished["winner_profile_ids"], [self.ids["Alex"]], template_id)
        state = machine.load_reward_state(self.paths)
        grants = [grant for grant in state["grants"].values() if grant["challenge_id"] == challenge_id]
        self.assertTrue(grants)
        self.assertEqual({grant["status"] for grant in grants}, {"done"}, [(grant["reward"], grant["status"], grant["last_error"]) for grant in grants])
        for command in server.commands:
            self.assertNotIn("\n", command)
        return finished

    def test_every_template_plays_through(self):
        for template_id in self.catalog["templates"]:
            with self.subTest(template=template_id):
                self.tearDown()
                self.setUp()
                self.play(template_id)

    def test_every_template_validates_with_overrides_and_rejects_foreign_state(self):
        for template_id in self.catalog["templates"]:
            with self.subTest(template=template_id):
                scheduled = api.preview(self.paths, template_id=template_id, overrides={"start_local": "2026-07-04 10:00"}, now=T0, tz_name=TZ, catalog=self.catalog)
                self.assertTrue(scheduled["valid"], scheduled["errors"])
                with self.assertRaises(api.ChallengeValidationError):
                    api.create_from_template(self.paths, template_id, {"status": "active"}, now=T0, catalog=self.catalog)
        self.assertEqual(machine.load_challenges(self.paths)["challenges"], [])


class PackagePlaythroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = api.load_catalog()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))

    def tearDown(self):
        self.tmp.cleanup()

    def test_parallel_packages_start_and_finish(self):
        for package_id in ("probewoche", "wochenende", "ferienwoche"):
            package = self.catalog["packages"][package_id]
            with self.subTest(package=package_id):
                self.tearDown()
                self.setUp()
                created = api.start_package(self.paths, package_id, now=T0, tz_name=TZ, catalog=self.catalog)
                self.assertEqual(len(created), len(package["templates"]))
                self.assertEqual(len({item["challenge_id"] for item in created}), len(created))
                duration = api.duration_seconds(package["duration"])
                for item, entry in zip(created, package["templates"]):
                    self.assertEqual(item["status"], "active")
                    self.assertEqual(item["package_id"], package_id)
                    self.assertEqual(item["end_at"], machine.iso(T0 + timedelta(seconds=duration)))
                    override = (entry.get("overrides") or {}).get("target_value")
                    if override is not None:
                        self.assertEqual(item["objectives"][0]["target_value"], override)
                for uuid in (UUID_A, UUID_B):
                    self.write_all(uuid, created, 0)
                machine.scheduler_tick(self.paths, now=T0 + timedelta(seconds=10), data_dir=self.data, active_world="world", tz_name=TZ)
                # Alex reaches every goal, Bea nothing: all challenges end with Alex as the only winner.
                for uuid, fraction in ((UUID_A, 1), (UUID_B, 0)):
                    self.write_all(uuid, created, fraction)
                server = FakeServer(online=["Alex", "Bea"])
                machine.scheduler_tick(self.paths, now=T0 + timedelta(seconds=20), data_dir=self.data, active_world="world", tz_name=TZ)
                result = machine.scheduler_tick(self.paths, now=T0 + timedelta(seconds=duration + 60), executor=server, data_dir=self.data, active_world="world", tz_name=TZ)
                self.assertEqual(len(result["ended"]), len(created))
                after = machine.load_challenges(self.paths)["challenges"]
                self.assertTrue(all(item["status"] == "completed" for item in after))
                self.assertTrue(all(item["winner_profile_ids"] == [self.ids["Alex"]] for item in after))
                grants = machine.load_reward_state(self.paths)["grants"].values()
                self.assertEqual({grant["status"] for grant in grants}, {"done"})

    def write_all(self, uuid, challenges, fraction):
        """All challenges of a package share one stats file per player: merge their objectives."""
        stats = {}
        for challenge in challenges:
            for objective in challenge["objectives"]:
                metric = machine.METRICS_BY_ID[objective["metric"]]
                category = stats.setdefault(metric["stat_category"], {})
                key = objective["material"] if metric["requires_material"] else metric["stat_keys"][0]
                category[key] = max(category.get(key, 0), int(objective["target"] * fraction))
        folder = self.data / "world" / "stats"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{uuid}.json").write_text(json.dumps({"stats": stats, "DataVersion": 3955}), encoding="utf-8")

    def test_package_with_scheduled_start_creates_planned_challenges(self):
        created = api.start_package(self.paths, "wochenende", start_local="2026-07-03 18:00", now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertEqual(len(created), 3)
        self.assertTrue(all(item["status"] == "planned" and item["start_at"] == "2026-07-03T16:00:00Z" for item in created))

    def test_dauerrotation_rotates_templates_weekly_and_rewards_on_revisit(self):
        created = api.start_package(self.paths, "dauerrotation", now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertEqual(len(created), 1)
        indexes = []
        for week in range(10):
            now = T0 + timedelta(weeks=week)
            machine.scheduler_tick(self.paths, now=now)
            rotation = machine.load_challenges(self.paths)["weekly_rotation"]
            current = machine.get_challenge_raw(self.paths, rotation["current_id"])
            if current["template_id"] == "tagesspieler":
                indexes.append(machine.load_reward_state(self.paths)["selections"][current["challenge_id"]]["bundle_index"])
            # Mark a real reward grant before ending, so the no-winner release does not undo the reservation.
            state = machine.load_reward_state(self.paths)
            rewards.queue_grants(state, current, [{"profile_id": self.ids["Alex"], "display_name": "Alex"}], now)
            machine.save_reward_state(self.paths, state)
            machine.finish_challenge(self.paths, current["challenge_id"], now=now, with_winners=False)
        self.assertEqual(indexes, [0, 1, 2, 0])

    def test_package_with_invalid_override_creates_nothing(self):
        with self.assertRaises(api.ChallengeValidationError):
            api.start_package(self.paths, "ferienwoche", overrides={"target_value": 0}, now=T0, catalog=self.catalog)
        with self.assertRaises(api.ChallengeValidationError):
            api.start_package(self.paths, "ferienwoche", overrides={"status": "active"}, now=T0, catalog=self.catalog)
        self.assertEqual(machine.load_challenges(self.paths)["challenges"], [])


if __name__ == "__main__":
    unittest.main()

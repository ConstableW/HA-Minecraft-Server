#!/usr/bin/env python3
"""Challenge API, catalog loader/schema and compatibility with the functions plugin_browser.py calls."""
import importlib.util
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from challenge_testlib import LIB, T0, TZ, UUID_A, UUID_B, add_players, api, machine, payload, progress_of, write_stats

RUNTIME_KEYS = {"started_at", "completed_at", "winner_profile_id", "winner_profile_ids", "winner_decided_at", "status", "reward_bundle_index", "paused_at"}


class CatalogTests(unittest.TestCase):
    def test_shipped_catalog_matches_schema_and_loads_completely(self):
        data = json.loads((LIB / "challenges_catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(api.schema_errors(data), [])
        catalog = api.load_catalog()
        self.assertEqual(catalog["errors"], [])
        self.assertEqual(len(catalog["templates"]), len(data["templates"]))
        templates = api.list_templates(catalog)
        self.assertEqual({item["difficulty"] for item in templates}, {"leicht", "mittel", "schwer"})
        weitwanderer = next(item for item in templates if item["id"] == "weitwanderer")
        self.assertEqual(weitwanderer["objectives"][0]["text"], "Zu Fuß: 5.000 m")
        self.assertEqual(weitwanderer["reward_selection"], "round_robin")
        self.assertEqual(api.list_packages(catalog)[0]["templates"][1]["overrides"], {"target_value": 128})

    def test_broken_entries_are_skipped_not_fatal(self):
        data = json.loads((LIB / "challenges_catalog.json").read_text(encoding="utf-8"))
        original_templates = {item["id"] for item in data["templates"]}
        original_packages = {item["id"] for item in data["packages"]}
        broken = json.loads(json.dumps(data["templates"][0]))
        broken["id"] = "kaputt"
        broken["objectives"][0]["metric"] = "experience_gain"
        evil = json.loads(json.dumps(data["templates"][1]))
        evil["id"] = "boese"
        evil["rewards"]["pool"][0].append({"type": "command_template", "template": "op {player}"})
        bad_item = json.loads(json.dumps(data["templates"][1]))
        bad_item["id"] = "tnt"
        bad_item["rewards"]["pool"][0][1]["item"] = "minecraft:tnt"
        data["templates"].extend([broken, evil, bad_item])
        data["packages"].append({"id": "luecke", "name": "Lücke", "duration": {"days": 1}, "templates": [{"template_id": "gibtsnicht"}]})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            catalog = api.load_catalog(path)
            missing = api.load_catalog(Path(tmp) / "fehlt.json")
        self.assertEqual(set(catalog["templates"]), original_templates)
        self.assertEqual(set(catalog["packages"]), original_packages)
        self.assertEqual(len(catalog["errors"]), 4)
        self.assertTrue(any("tnt" in error and "Item-Liste" in error for error in catalog["errors"]))
        self.assertEqual(missing["templates"], {})
        self.assertTrue(missing["errors"])


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = machine.data_paths(self.data)
        self.ids = add_players(self.paths, ("Alex", UUID_A), ("Bea", UUID_B))
        self.catalog = api.load_catalog()

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, now):
        return machine.scheduler_tick(self.paths, now=now, data_dir=self.data, active_world="world", tz_name=TZ)

    def test_preview_does_not_save_and_reports_field_errors(self):
        result = api.preview(self.paths, template_id="weitwanderer", overrides={"target_value": 3, "target_unit": "km", "start_local": "2026-07-04 10:00", "duration_days": 2}, now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertTrue(result["valid"], result["errors"])
        self.assertIn("Zu Fuß: 3 km", result["summary"])
        self.assertIn("Sa, 04.07.2026 10:00 Uhr", result["summary"])
        self.assertIn("reihum", result["summary"])
        self.assertIn("Weitwanderer", result["login_preview"])
        bad = api.preview(self.paths, template_id="erzbaron", overrides={"target_value": 5_000_000}, now=T0, catalog=self.catalog)
        self.assertFalse(bad["valid"])
        self.assertIn("objectives.0.target_value", bad["field_errors"])
        self.assertIn("Zielwert muss zwischen 1 und 1.000.000 Stück liegen", bad["errors"][0])
        unknown = api.preview(self.paths, template_id="erzbaron", overrides={"command": "op Alex"}, catalog=self.catalog)
        self.assertFalse(unknown["valid"])
        self.assertFalse(self.paths["challenges"].exists())

    def test_create_from_template_with_overrides(self):
        created = api.create_from_template(self.paths, "weitwanderer", {"name": "Sommerwanderer", "target_value": 3, "target_unit": "km", "duration_days": 3, "start_local": "2026-07-04 10:00"}, now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertEqual(created["challenge_id"], "weitwanderer_20260701")
        self.assertEqual(created["start_at"], "2026-07-04T08:00:00Z")
        self.assertEqual((created["end_mode"], created["duration_seconds"]), ("duration", 3 * 86400))
        self.assertEqual(created["objectives"][0]["target"], 300_000)
        self.assertEqual(created["template_id"], "weitwanderer")
        again = api.create_from_template(self.paths, "weitwanderer", now=T0, catalog=self.catalog)
        self.assertEqual(again["challenge_id"], "weitwanderer_20260701_2")
        with self.assertRaises(api.ChallengeValidationError):
            api.create_from_template(self.paths, "gibtsnicht", catalog=self.catalog)

    def test_update_rules(self):
        created = api.create(self.paths, payload("Laufen", "walk", 100, "m"), T0)
        updated = api.update(self.paths, created["challenge_id"], {"name": "Laufen neu", "status": "draft", "end_local": "2026-07-10 20:00"}, T0, TZ)
        self.assertEqual((updated["name"], updated["status"], updated["end_mode"], updated["end_at"]), ("Laufen neu", "draft", "scheduled", "2026-07-10T18:00:00Z"))
        with self.assertRaises(api.ChallengeValidationError) as ctx:
            api.update(self.paths, created["challenge_id"], {"objectives": [{"id": "ziel", "metric": "walk", "target_value": -5, "target_unit": "m"}]}, T0)
        self.assertIn("objectives.0.target_value", ctx.exception.field_errors)
        api.update(self.paths, created["challenge_id"], {"status": "planned"}, T0)
        api.start(self.paths, created["challenge_id"], T0)
        live = api.update(self.paths, created["challenge_id"], {"objectives": [{"id": "ziel", "name": "Laufen", "metric": "walk", "target_value": 2, "target_unit": "km"}]}, T0)
        self.assertEqual(live["objectives"][0]["target"], 200_000)
        self.assertEqual(machine.load_progress(self.paths)["progress"][created["challenge_id"]][self.ids["Alex"]]["progress"]["ziel"]["target"], 200_000)
        for change in ({"winner_mode": "highest_value_at_end"}, {"start_local": "2026-08-01 10:00"}, {"status": "completed"}):
            with self.assertRaises(api.ChallengeValidationError):
                api.update(self.paths, created["challenge_id"], change, T0)

    def test_lifecycle_duplicate_pause_resume_end_cancel_delete(self):
        created = api.create(self.paths, payload("Laufen", "walk", 100, "m"), T0)
        api.start(self.paths, created["challenge_id"], T0)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 1000})
        self.tick(T0 + timedelta(seconds=20))
        self.assertEqual(api.pause(self.paths, created["challenge_id"], T0)["status"], "paused")
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 9000})
        self.tick(T0 + timedelta(seconds=30))
        self.assertEqual(api.resume(self.paths, created["challenge_id"], T0)["status"], "active")
        self.tick(T0 + timedelta(seconds=40))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 9500})
        self.tick(T0 + timedelta(seconds=50))
        self.assertEqual(progress_of(self.paths, created["challenge_id"], self.ids["Alex"]), 1500, "pause time does not count")
        copy = api.duplicate(self.paths, created["challenge_id"])
        self.assertEqual(copy["status"], "planned")
        self.assertNotIn("started_at", copy)
        with self.assertRaises(ValueError):
            api.delete(self.paths, created["challenge_id"])
        ended = api.end(self.paths, created["challenge_id"], T0 + timedelta(minutes=1))
        self.assertEqual(ended["status"], "completed")
        self.assertEqual(ended["winner_profile_ids"], [], "nobody reached the goal")
        api.delete(self.paths, created["challenge_id"])
        self.assertIsNone(machine.get_challenge_raw(self.paths, created["challenge_id"]))
        self.assertEqual(machine.load_history(self.paths)["completed"][-1]["challenge_id"], created["challenge_id"])
        cancelled = api.cancel(self.paths, copy["challenge_id"], T0)
        self.assertEqual(cancelled["status"], "cancelled")
        api.delete(self.paths, copy["challenge_id"])

    def test_start_package_runs_challenges_in_parallel(self):
        created = api.start_package(self.paths, "probewoche", now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertEqual(len(created), 3)
        self.assertTrue(all(item["status"] == "active" and item["package_id"] == "probewoche" for item in created))
        self.assertTrue(all(item["end_at"] == "2026-07-08T10:00:00Z" for item in created))
        erz = next(item for item in created if item["template_id"] == "erzbaron")
        self.assertEqual(erz["objectives"][0]["target_value"], 128)
        scheduled = api.start_package(self.paths, "probewoche", start_local="2026-07-11 09:00", now=T0, tz_name=TZ, catalog=self.catalog)
        self.assertTrue(all(item["status"] == "planned" and item["start_at"] == "2026-07-11T07:00:00Z" for item in scheduled))
        with self.assertRaises(api.ChallengeValidationError):
            api.start_package(self.paths, "probewoche", overrides={"target_value": 0}, now=T0, catalog=self.catalog)
        self.assertEqual(len(machine.load_challenges(self.paths)["challenges"]), 6, "invalid package creates nothing")

    def test_export_import_round_trip(self):
        first = api.create_from_template(self.paths, "nachtwache", now=T0, catalog=self.catalog)
        api.start(self.paths, first["challenge_id"], T0)
        exported = api.export_json(self.paths)
        data = json.loads(exported)
        self.assertEqual(data["format"], "hassos-challenges")
        item = data["challenges"][0]
        self.assertFalse(RUNTIME_KEYS & set(item))
        self.assertNotIn("legacy", item)
        result = api.import_json(self.paths, exported, now=T0)
        self.assertEqual(result["errors"], [])
        imported = machine.get_challenge_raw(self.paths, result["imported"][0])
        self.assertNotEqual(imported["challenge_id"], first["challenge_id"])
        self.assertEqual(imported["status"], "draft")
        for key in ("objectives", "reward_pool", "winner_mode", "ranking_objective_id", "duration_seconds", "login_text", "exclude_ops"):
            self.assertEqual(imported[key], machine.get_challenge_raw(self.paths, first["challenge_id"])[key], key)
        bad = json.loads(exported)
        bad["challenges"].append({"name": "Böse", "objectives": [{"metric": "walk", "target_value": 5}], "reward_pool": {"selection": "fixed", "bundles": [[{"type": "command_template", "template": "op x"}]]}})
        mixed = api.import_json(self.paths, json.dumps(bad), now=T0)
        self.assertEqual(len(mixed["imported"]), 1)
        self.assertTrue(any("nicht mehr unterstützt" in error for error in mixed["errors"]))
        for text in ("kein json", json.dumps({"format": "fremd", "challenges": []})):
            with self.assertRaises(api.ChallengeValidationError):
                api.import_json(self.paths, text)

    def test_list_status_human_units_ranking_and_remaining_time(self):
        created = api.create(self.paths, payload("Laufen", "walk", 100, "m", end_mode="duration", duration_seconds=2 * 86400), T0)
        api.start(self.paths, created["challenge_id"], T0)
        api.create_from_template(self.paths, "erzbaron", {"start_local": "2026-07-04 10:00"}, now=T0, tz_name=TZ, catalog=self.catalog)
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 0})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 0})
        self.tick(T0 + timedelta(seconds=10))
        write_stats(self.data, UUID_A, custom={"walk_one_cm": 5000})
        write_stats(self.data, UUID_B, custom={"walk_one_cm": 7000})
        self.tick(T0 + timedelta(seconds=20))
        status = api.list_status(self.paths, now=T0 + timedelta(hours=1), tz_name=TZ)
        active = status["active"][0]
        self.assertEqual(active["remaining_text"], "1 T 23 Std")
        self.assertEqual([row["display_name"] for row in active["ranking"]], ["Bea", "Alex"])
        self.assertEqual(active["ranking"][0]["objectives"][0]["text"], "70 / 100 m")
        self.assertEqual(active["ranking"][0]["percent"], 70)
        self.assertEqual(status["scheduled"][0]["name"], "Erzbaron")
        self.assertEqual(api.metrics()[0]["id"], "blocks_mined")
        self.assertIn("minecraft:diamond", api.reward_catalog()["items"])


class CompatibilityTests(unittest.TestCase):
    """plugin_browser.py loads challenge_machine via spec_from_file_location and calls these functions."""

    def load_like_plugin_browser(self):
        spec = importlib.util.spec_from_file_location("challenge_machine", LIB / "challenge_machine.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_old_function_names_and_ui_payloads_still_work(self):
        challenge = self.load_like_plugin_browser()
        for name in (
            "data_paths", "overview", "account_key", "get_challenge", "link_accounts", "unlink_account", "update_profile",
            "visible_title_commands", "save_challenge", "validate_challenge", "start_challenge", "deactivate_challenge",
            "complete_challenge", "completion_summary", "duplicate_challenge", "delete_challenge",
        ):
            self.assertTrue(callable(getattr(challenge, name)), name)
        with tempfile.TemporaryDirectory() as tmp:
            paths = challenge.data_paths(tmp)
            accounts = [{"platform": "java", "uuid": UUID_A, "name": "Alex"}, {"platform": "bedrock", "uuid": UUID_B, "name": ".Bea"}]
            overview = challenge.overview(paths, accounts, [])
            self.assertEqual(overview["profile_count"], 2)
            keys = [account.get("key") or challenge.account_key(account) for profile in overview["profiles"] for account in profile["accounts"]]
            # Exactly the dict plugin_browser.challenge_action builds for save_challenge.
            form_payload = {
                "challenge_id": "", "name": "Minenwoche", "description": "Baue Stein ab", "category": "mining", "icon": "mdi:trophy",
                "participant_mode": "all_known", "selected_profiles": [], "start_mode": "manual", "start_at": "", "end_mode": "manual",
                "end_at": "", "duration_seconds": "0", "winner_mode": "first_completion", "tie_break": "manual_decision",
                "title": "Minenkoenig", "allow_late_join": True, "exclude_ops": False, "status": "planned", "ranking_objective_id": "goal_1",
                "objectives": [{"id": "goal_1", "name": "Stein", "type": "block_break", "material": "minecraft:stone", "target": "1000", "world_scope": "all", "count_mode": "challenge_delta"}],
            }
            saved = challenge.save_challenge(paths, form_payload)
            self.assertEqual(saved["objectives"][0]["type"], "block_break")
            self.assertEqual(saved["objectives"][0]["target"], 1000)
            validation = challenge.validate_challenge(saved, overview["profiles"], [])
            self.assertTrue(validation["valid"], validation)
            started = challenge.start_challenge(paths, saved["challenge_id"], overview["profiles"], [])
            second = challenge.save_challenge(paths, dict(form_payload, name="Zweite", challenge_id=""))
            challenge.start_challenge(paths, second["challenge_id"], overview["profiles"], [])  # no single-active limit any more
            ui = challenge.overview(paths, accounts, [])
            self.assertEqual(len(ui["active"]), 2)
            for item in ui["active"] + ui["planned"] + ui["completed"]:
                ", ".join(f"{obj.get('name') or obj.get('id')} ({obj.get('target')})" for obj in item.get("objectives") or [])
                titles = ", ".join(str(r.get("title")) for r in item.get("rewards") or [] if r.get("type") == "rotating_challenge_title")
                self.assertEqual(titles, "Minenkoenig")
            edit = challenge.get_challenge(paths, started["challenge_id"])
            self.assertEqual(edit["objectives"][0]["type"], "block_break")
            # Old edit form posts raw target and the hidden status; unit and meaning stay.
            edited = dict(form_payload, challenge_id=started["challenge_id"], status="active", title="Minenkaiser")
            edited["objectives"] = [dict(form_payload["objectives"][0], target="1500")]
            challenge.save_challenge(paths, edited)
            stored = machine.get_challenge_raw(machine.data_paths(tmp), started["challenge_id"])
            self.assertEqual((stored["objectives"][0]["target_value"], stored["objectives"][0]["target_unit"]), (1500, "Stück"))
            self.assertEqual(challenge.title_for_challenge(stored), "Minenkaiser")
            profile_id = ui["profiles"][0]["profile_id"]
            challenge.update_profile(paths, profile_id, {"display_name": "Alex", "current_title": "", "tags": "a,b", "birthday": "", "enabled": True, "external_progress_enabled": False})
            self.assertTrue(challenge.visible_title_commands(paths, profile_id, "FoodWalker"))
            linked = challenge.link_accounts(paths, keys, "Alex")
            challenge.unlink_account(paths, keys[1])
            self.assertEqual(len(linked["accounts"]), 2)
            completed = challenge.complete_challenge(paths, started["challenge_id"])
            self.assertEqual(completed["status"], "completed")
            self.assertTrue(challenge.completion_summary(paths, started["challenge_id"])["completed"])
            copy = challenge.duplicate_challenge(paths, started["challenge_id"])
            self.assertEqual(copy["status"], "planned")
            deactivated = challenge.deactivate_challenge(paths, second["challenge_id"])
            self.assertEqual(deactivated["status"], "planned")
            self.assertEqual(machine.load_history(machine.data_paths(tmp))["completed"][-1]["archive_reason"], "deactivated")
            challenge.start_challenge(paths, second["challenge_id"], overview["profiles"], [])
            existing = challenge.get_challenge(paths, second["challenge_id"])
            deleted = challenge.delete_challenge(paths, second["challenge_id"], allow_active=True)
            self.assertEqual(deleted["challenge_id"], existing["challenge_id"])
            self.assertIsNone(challenge.get_challenge(paths, second["challenge_id"]))


if __name__ == "__main__":
    unittest.main()

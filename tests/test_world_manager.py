#!/usr/bin/env python3
import importlib.util
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft" / "world_manager.py"

spec = importlib.util.spec_from_file_location("world_manager", MODULE_PATH)
world_manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(world_manager)


def make_world(root, name):
    path = Path(root) / name
    path.mkdir(parents=True)
    (path / "level.dat").write_bytes(b"test")
    return path


def test_legacy_slots_migrate_without_touching_world_folders():
    with tempfile.TemporaryDirectory() as tmp:
        make_world(tmp, "Locotopia")
        make_world(tmp, "Loszwergtown")
        (Path(tmp) / "Locotopia_nether").mkdir()
        options = {
            "world_slot": "WORLD_2",
            "level_name": "world",
            "world_1_name": "Locotopia",
            "world_1_server_name": "Locotopia",
            "world_1_owner": "NachoLoco",
            "world_2_name": "Loszwergtown",
            "world_2_server_name": "Loszwerg Town",
            "world_2_owner": "Spieler2",
        }
        result = world_manager.reconcile_options(options, tmp)
        resolved = world_manager.resolve(result["options"], tmp)
        folders = {item["folder"] for item in result["options"]["worlds"]}
        assert resolved["folder"] == "Loszwergtown"
        assert folders == {"Locotopia", "Loszwergtown", "world"}
        assert "Locotopia_nether" not in folders


def test_reconcile_marks_missing_and_adds_new_direct_worlds():
    with tempfile.TemporaryDirectory() as tmp:
        make_world(tmp, "FreshWorld")
        options = {
            "active_world": "old",
            "worlds": [
                {
                    "id": "old",
                    "folder": "MissingWorld",
                    "display_name": "Missing World",
                    "owner": "Admin",
                    "enabled": True,
                    "archived": False,
                }
            ],
        }
        result = world_manager.reconcile_options(options, tmp)
        worlds = {item["id"]: item for item in result["options"]["worlds"]}
        assert worlds["old"]["missing"] is True
        assert worlds["freshworld"]["folder"] == "FreshWorld"
        assert result["options"]["active_world"] == "old"


def test_activate_uses_dynamic_world_id():
    with tempfile.TemporaryDirectory() as tmp:
        make_world(tmp, "Locotopia")
        options = {
            "active_world": "locotopia",
            "worlds": [
                {
                    "id": "locotopia",
                    "folder": "Locotopia",
                    "display_name": "Locotopia",
                    "owner": "NachoLoco",
                    "enabled": True,
                    "archived": False,
                }
            ],
        }
        result = world_manager.activate_world(options, tmp, "locotopia")
        assert result["folder"] == "Locotopia"
        assert options["level_name"] == "Locotopia"


def test_activate_missing_registered_world_when_creation_is_allowed():
    with tempfile.TemporaryDirectory() as tmp:
        options = {
            "allow_create_worlds": True,
            "active_world": "old",
            "worlds": [
                {
                    "id": "testwelt1",
                    "folder": "Testwelt1",
                    "display_name": "Testwelt1",
                    "owner": "",
                    "enabled": True,
                    "archived": False,
                }
            ],
        }
        result = world_manager.activate_world(options, tmp, "testwelt1")
        assert result["folder"] == "Testwelt1"
        assert options["active_world"] == "testwelt1"
        assert options["level_name"] == "Testwelt1"


def test_activate_missing_registered_world_blocks_when_creation_is_disabled():
    with tempfile.TemporaryDirectory() as tmp:
        options = {
            "allow_create_worlds": False,
            "active_world": "old",
            "worlds": [
                {
                    "id": "testwelt1",
                    "folder": "Testwelt1",
                    "display_name": "Testwelt1",
                    "owner": "",
                    "enabled": True,
                    "archived": False,
                }
            ],
        }
        try:
            world_manager.activate_world(options, tmp, "testwelt1")
        except RuntimeError as exc:
            assert "missing" in str(exc)
        else:
            raise AssertionError("missing world activation should fail when allow_create_worlds is false")


if __name__ == "__main__":
    test_legacy_slots_migrate_without_touching_world_folders()
    test_reconcile_marks_missing_and_adds_new_direct_worlds()
    test_activate_uses_dynamic_world_id()
    test_activate_missing_registered_world_when_creation_is_allowed()
    test_activate_missing_registered_world_blocks_when_creation_is_disabled()
    print("world_manager tests passed")

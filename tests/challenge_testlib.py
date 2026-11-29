"""Shared helpers for the challenge test suites (not a suite itself)."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "minecraft-java" / "rootfs" / "usr" / "local" / "lib" / "ha-minecraft"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

import challenge_api as api  # noqa: E402,F401
import challenge_machine as machine  # noqa: E402,F401
import challenge_rewards as rewards  # noqa: E402,F401

UUID_A = "11111111-1111-4111-8111-111111111111"
UUID_B = "22222222-2222-4222-8222-222222222222"
UUID_C = "33333333-3333-4333-8333-333333333333"
T0 = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
TZ = "Europe/Berlin"


class FakeServer:
    """Injectable command executor (instead of RCON)."""

    def __init__(self, online=()):
        self.online = list(online)
        self.commands = []
        self.fail_substrings = set()

    def __call__(self, command):
        self.commands.append(command)
        if command == "list":
            return True, f"There are {len(self.online)} of a max of 20 players online: {', '.join(self.online)}"
        if any(part in command for part in self.fail_substrings):
            return False, "error"
        return True, ""

    def sent(self, prefix=""):
        return [command for command in self.commands if command != "list" and command.startswith(prefix)]


def add_players(paths, *players):
    machine.ensure_profiles_for_accounts(paths, [{"platform": "java", "name": name, "uuid": uuid} for name, uuid in players])
    by_name = {}
    for profile in machine.load_profiles(paths)["profiles"]:
        for account in profile["accounts"]:
            by_name[account["name"]] = profile["profile_id"]
    return by_name


def write_stats(data_dir, uuid, world="world", custom=None, mined=None, killed=None):
    stats = {}
    if custom:
        stats["minecraft:custom"] = {f"minecraft:{key}": value for key, value in custom.items()}
    if mined:
        stats["minecraft:mined"] = {f"minecraft:{key}": value for key, value in mined.items()}
    if killed:
        stats["minecraft:killed"] = {f"minecraft:{key}": value for key, value in killed.items()}
    folder = Path(data_dir) / world / "stats"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{uuid}.json").write_text(json.dumps({"stats": stats, "DataVersion": 3955}), encoding="utf-8")


def payload(name, metric, target_value, unit, material="", **extra):
    data = {
        "name": name,
        "description": f"{name} Test",
        "objectives": [{"id": "ziel", "name": name, "metric": metric, "material": material, "target_value": target_value, "target_unit": unit}],
        "winner_mode": "first_completion",
        "end_mode": "manual",
        "reward_pool": {"selection": "fixed", "bundles": [[{"type": "item", "item": "minecraft:diamond", "amount": 2}]]},
    }
    data.update(extra)
    return data


def progress_of(paths, challenge_id, profile_id, objective_id="ziel"):
    rows = machine.load_progress(paths)["progress"].get(challenge_id) or {}
    return int(((rows.get(profile_id) or {}).get("progress") or {}).get(objective_id, {}).get("current") or 0)


def tellraw_json(command):
    parts = command.split(" ", 2)
    return parts[1], json.loads(parts[2])

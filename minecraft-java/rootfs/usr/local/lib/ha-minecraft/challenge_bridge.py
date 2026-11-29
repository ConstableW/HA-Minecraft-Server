#!/usr/bin/env python3
"""In-game /challenge responder: shows every running challenge with progress in human units."""
import json
import re
import sys
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import challenge_machine as machine  # noqa: E402
import challenge_rewards as rewards  # noqa: E402


COMMAND_RE = re.compile(r"\]: (?P<player>[A-Za-z0-9_\.]{1,32}) issued server command: /(?P<command>chall?enge|challange)(?:\s|$)", re.IGNORECASE)


def read_json(path, default):
    source = Path(path)
    if not source.is_file():
        return default
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default
    return data if isinstance(data, type(default)) else default


def read_new_log(data_dir, state_file):
    log_path = Path(data_dir) / "logs" / "latest.log"
    state_path = Path(state_file)
    if not log_path.is_file():
        return ""
    try:
        offset = int(state_path.read_text(encoding="utf-8").strip()) if state_path.is_file() else 0
    except (OSError, ValueError):
        offset = 0
    size = log_path.stat().st_size
    if offset > size:
        offset = 0
    with log_path.open("rb") as handle:
        handle.seek(offset)
        payload = handle.read(100_000)
        next_offset = handle.tell()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(str(next_offset), encoding="utf-8")
    return payload.decode("utf-8", errors="replace")


def challenge_paths(data_dir):
    return machine.data_paths(data_dir)


def active_challenges(paths):
    return [item for item in machine.load_challenges(paths)["challenges"] if item.get("status") in {"active", "paused"}]


def active_challenge(paths):
    """Compat: first running challenge."""
    items = active_challenges(paths)
    return items[0] if items else None


def profile_for_player(paths, player):
    data = machine.load_profiles(paths)
    lowered = str(player or "").lower()
    for profile in data.get("profiles") or []:
        for account in profile.get("accounts") or []:
            names = {
                str(account.get("name") or "").lower(),
                str(account.get("server_name") or "").lower(),
                str(account.get("display_name") or "").lower(),
            }
            if lowered in names:
                return profile
    return None


def player_progress(paths, challenge_id, profile_id):
    data = machine.load_progress(paths)
    return ((data.get("progress") or {}).get(challenge_id) or {}).get(profile_id) or {}


def tellraw_target(player, profile=None):
    """Valid player name, else the account UUID (e.g. Bedrock names with a prefix)."""
    name = str(player or "")
    if rewards.PLAYER_NAME_RE.fullmatch(name):
        return name
    for account in (profile or {}).get("accounts") or []:
        if str(account.get("server_name") or account.get("name") or "").lower() == name.lower():
            uuid_value = str(account.get("uuid") or "").lower()
            if rewards.UUID_RE.fullmatch(uuid_value):
                return uuid_value
    return ""


def tellraw(target, parts):
    if not target:
        return ""
    return f"tellraw {target} {rewards.json_text(parts)}"


def status_commands(data_dir, player):
    paths = challenge_paths(data_dir)
    profile = profile_for_player(paths, player)
    target = tellraw_target(player, profile)
    challenges = active_challenges(paths)
    if not challenges:
        return [command for command in [tellraw(target, [{"text": "[Challenge] ", "color": "gold"}, {"text": "Aktuell ist keine Challenge aktiv.", "color": "gray"}])] if command]
    commands = []
    for challenge in challenges:
        progress = player_progress(paths, challenge.get("challenge_id"), profile.get("profile_id")) if profile else {}
        paused = " (pausiert)" if challenge.get("status") == "paused" else ""
        commands.append(
            tellraw(
                target,
                [
                    {"text": "[Challenge] ", "color": "gold"},
                    {"text": rewards.safe_display(challenge.get("name") or challenge.get("challenge_id"), 60) + paused, "color": "yellow"},
                    {"text": f" - {rewards.safe_display(challenge.get('description') or 'keine Beschreibung', 160)}", "color": "white"},
                    {"text": f" · Ende: {machine.end_text(challenge)}", "color": "gray"},
                ],
            )
        )
        rows = progress.get("progress") or {}
        for objective in challenge.get("objectives") or []:
            objective_id = str(objective.get("id") or "")
            row = rows.get(objective_id) or {}
            unit = objective.get("target_unit") or "Stück"
            current = machine.from_internal(row.get("current"), unit, 1 if machine.UNITS.get(unit, {}).get("factor", 1) > 1 else 0)
            commands.append(
                tellraw(
                    target,
                    [
                        {"text": " - ", "color": "dark_gray"},
                        {"text": rewards.safe_display(objective.get("name") or objective_id, 60), "color": "aqua"},
                        {"text": f": {machine.format_number(current)}/{machine.format_number(objective.get('target_value') or 0)} {unit}", "color": "white"},
                    ],
                )
            )
    return [command for command in commands if command]


def main(argv):
    if len(argv) < 3:
        print("usage: challenge_bridge.py DATA_DIR STATE_FILE", file=sys.stderr)
        return 2
    data_dir, state_file = argv[1], argv[2]
    text = read_new_log(data_dir, state_file)
    seen = set()
    for line in text.splitlines():
        match = COMMAND_RE.search(line)
        if not match:
            continue
        player = match.group("player")
        if player in seen:
            continue
        seen.add(player)
        for command in status_commands(data_dir, player):
            print(command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

#!/usr/bin/env python3
"""Challenge core: model, units, metrics, parallel challenges, scheduler, migration.

Data lives under <data>/challenges/. Schema version 2 (see SCHEMA_VERSION).
The functions plugin_browser.py imported before version 2 keep their names and
signatures (compat wrappers); new code should use challenge_api.py.
"""
import contextlib
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import challenge_rewards as rewards  # noqa: E402
import rcon_client  # noqa: E402

try:  # fcntl on Linux (production), msvcrt on Windows (development host)
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover - platform dependent
    fcntl = None
try:
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover - platform dependent
    msvcrt = None
try:
    import zoneinfo
except ImportError:  # pragma: no cover
    zoneinfo = None


SCHEMA_VERSION = 2
STATE_VERSION = 2
SAFE_ID = re.compile(r"[^a-z0-9_]+")
CHALLENGE_ID_RE = re.compile(r"^[a-z0-9_]{1,64}$")
WORLD_SCOPE_RE = re.compile(r"^[A-Za-z0-9_. -]{1,64}$")
MATERIAL_RE = re.compile(r"^[a-z0-9_.-]+:[a-z0-9_./-]+$")
STATUSES = ("draft", "planned", "active", "paused", "completed", "cancelled")
START_MODES = ("manual", "immediate", "scheduled")
END_MODES = ("manual", "scheduled", "duration", "first_completion")
KNOWN_WINNER_MODES = {"first_completion", "highest_value_at_end", "individual_completion"}
MAX_OBJECTIVES = 8
DURATION_MIN_SECONDS = 60
DURATION_MAX_SECONDS = 365 * 86400
DEFAULT_TZ = "Europe/Berlin"

# --------------------------------------------------------------------------- units

UNITS = {
    "Stück": {"family": "count", "factor": 1, "min": 1, "max": 1_000_000, "decimals": 0},
    "cm": {"family": "distance", "factor": 1, "min": 1, "max": 1_000_000_000, "decimals": 0},
    "m": {"family": "distance", "factor": 100, "min": 1, "max": 10_000_000, "decimals": 0},
    "km": {"family": "distance", "factor": 100_000, "min": 0.1, "max": 100_000, "decimals": 2},
    "Ticks": {"family": "time", "factor": 1, "min": 1, "max": 2_000_000_000, "decimals": 0},
    "s": {"family": "time", "factor": 20, "min": 1, "max": 10_000_000, "decimals": 0},
    "min": {"family": "time", "factor": 1200, "min": 1, "max": 1_000_000, "decimals": 0},
    "h": {"family": "time", "factor": 72_000, "min": 0.5, "max": 10_000, "decimals": 1},
    "Herzen": {"family": "damage", "factor": 20, "min": 0.5, "max": 1_000_000, "decimals": 1},
    "Schadenspunkte": {"family": "damage", "factor": 1, "min": 1, "max": 2_000_000_000, "decimals": 0},
    "Rohwert": {"family": "raw", "factor": 1, "min": 1, "max": 2_000_000_000, "decimals": 0},
}
FAMILY_UNITS = {
    "count": ["Stück"],
    "distance": ["m", "km", "cm"],
    "time": ["min", "h", "s", "Ticks"],
    "damage": ["Herzen", "Schadenspunkte"],
    "raw": ["Rohwert"],
}
# Unit that stores the stat value 1:1 (cm, ticks, tenths of health points).
FAMILY_RAW_UNIT = {"count": "Stück", "distance": "cm", "time": "Ticks", "damage": "Schadenspunkte", "raw": "Rohwert"}
UNIT_ALIASES = {
    "": "", "stk": "Stück", "stück": "Stück", "stueck": "Stück", "x": "Stück", "anzahl": "Stück",
    "zentimeter": "cm", "meter": "m", "kilometer": "km", "ticks": "Ticks", "tick": "Ticks",
    "sekunden": "s", "sek": "s", "minuten": "min", "stunden": "h", "std": "h",
    "herz": "Herzen", "herzen": "Herzen", "schadenspunkte": "Schadenspunkte", "rohwert": "Rohwert",
}

# --------------------------------------------------------------------------- metrics

CUSTOM = "minecraft:custom"
DISTANCE_STAT_KEYS = {
    "minecraft:walk_one_cm",
    "minecraft:sprint_one_cm",
    "minecraft:crouch_one_cm",
    "minecraft:swim_one_cm",
    "minecraft:fall_one_cm",
    "minecraft:climb_one_cm",
    "minecraft:fly_one_cm",
    "minecraft:walk_on_water_one_cm",
    "minecraft:walk_under_water_one_cm",
    "minecraft:boat_one_cm",
    "minecraft:minecart_one_cm",
    "minecraft:horse_one_cm",
    "minecraft:pig_one_cm",
    "minecraft:strider_one_cm",
    "minecraft:aviate_one_cm",
}


def _metric(metric_id, name, category, keys=None, family="count", unit="Stück", material="", legacy_type="", source="stats", offered=True):
    return {
        "id": metric_id,
        "name": name,
        "stat_category": category,
        "stat_keys": list(keys or []),
        "internal_unit": FAMILY_RAW_UNIT[family],
        "display_unit": unit,
        "factor": UNITS[unit]["factor"],
        "units": list(FAMILY_UNITS[family]),
        "family": family,
        "requires_material": bool(material),
        "material_kind": material,
        "legacy_type": legacy_type,
        "source": source,
        # False: internal metric, not offered for new objectives (existing data keeps working).
        "offered": offered,
    }


# Only metrics that vanilla statistics (stats/<uuid>.json) really count.
METRICS = [
    _metric("blocks_mined", "Blöcke abbauen", "minecraft:mined", material="block", legacy_type="block_break"),
    _metric("blocks_placed", "Blöcke platzieren (Item benutzt)", "minecraft:used", material="item", legacy_type="block_place"),
    _metric("items_crafted", "Items herstellen", "minecraft:crafted", material="item", legacy_type="item_craft"),
    _metric("items_picked_up", "Items aufsammeln", "minecraft:picked_up", material="item", legacy_type="item_collect"),
    _metric("mobs_killed", "Bestimmte Mobs töten", "minecraft:killed", material="entity", legacy_type="mob_kill"),
    _metric("mob_kills", "Mobs töten (alle)", CUSTOM, ["minecraft:mob_kills"]),
    _metric("player_kills", "Spieler besiegen", CUSTOM, ["minecraft:player_kills"]),
    _metric("deaths", "Tode", CUSTOM, ["minecraft:deaths"]),
    _metric("play_time", "Spielzeit", CUSTOM, ["minecraft:play_time", "minecraft:play_one_minute"], "time", "h", legacy_type="play_time"),
    _metric("distance_total", "Strecke gesamt", CUSTOM, sorted(DISTANCE_STAT_KEYS), "distance", "m", legacy_type="distance_travel"),
    _metric("on_foot", "Zu Fuß (gehen, sprinten, schleichen)", CUSTOM, ["minecraft:walk_one_cm", "minecraft:sprint_one_cm", "minecraft:crouch_one_cm"], "distance", "m"),
    _metric("walk", "Gehen", CUSTOM, ["minecraft:walk_one_cm"], "distance", "m"),
    _metric("sprint", "Sprinten", CUSTOM, ["minecraft:sprint_one_cm"], "distance", "m"),
    _metric("swim", "Schwimmen", CUSTOM, ["minecraft:swim_one_cm"], "distance", "m"),
    _metric("walk_under_water", "Unter Wasser gehen", CUSTOM, ["minecraft:walk_under_water_one_cm"], "distance", "m"),
    _metric("climb", "Klettern", CUSTOM, ["minecraft:climb_one_cm"], "distance", "m"),
    _metric("crouch", "Schleichen", CUSTOM, ["minecraft:crouch_one_cm"], "distance", "m"),
    _metric("fly", "Fliegen (Kreativ/Fly)", CUSTOM, ["minecraft:fly_one_cm"], "distance", "m"),
    _metric("elytra", "Elytra-Flug", CUSTOM, ["minecraft:aviate_one_cm"], "distance", "km"),
    _metric("boat", "Bootfahren", CUSTOM, ["minecraft:boat_one_cm"], "distance", "m"),
    _metric("horse", "Reiten (Pferd)", CUSTOM, ["minecraft:horse_one_cm"], "distance", "m"),
    _metric("minecart", "Lorenfahren", CUSTOM, ["minecraft:minecart_one_cm"], "distance", "m"),
    _metric("jumps", "Sprünge", CUSTOM, ["minecraft:jump"]),
    _metric("damage_dealt", "Schaden austeilen", CUSTOM, ["minecraft:damage_dealt"], "damage", "Herzen"),
    _metric("damage_taken", "Schaden einstecken", CUSTOM, ["minecraft:damage_taken"], "damage", "Herzen"),
    _metric("fish_caught", "Fische fangen", CUSTOM, ["minecraft:fish_caught"]),
    _metric("animals_bred", "Tiere züchten", CUSTOM, ["minecraft:animals_bred"]),
    _metric("villager_trades", "Mit Dorfbewohnern handeln", CUSTOM, ["minecraft:traded_with_villager"]),
    _metric("items_enchanted", "Items verzaubern", CUSTOM, ["minecraft:enchant_item"]),
    _metric("raids_won", "Überfälle abwehren", CUSTOM, ["minecraft:raid_win"]),
    _metric("custom_stat", "Eigene Statistik (Rohwert)", CUSTOM, family="raw", unit="Rohwert", material="custom_stat", legacy_type="minecraft_stat"),
    _metric("external_progress", "Manueller Fortschritt (intern, kein Aufrufer)", "", source="manual", legacy_type="external_progress", offered=False),
]
METRICS_BY_ID = {metric["id"]: metric for metric in METRICS}
LEGACY_TYPE_TO_METRIC = {metric["legacy_type"]: metric["id"] for metric in METRICS if metric["legacy_type"]}
# Custom stat key -> metric id, for old "minecraft_stat" objectives with a known key.
CUSTOM_KEY_TO_METRIC = {
    metric["stat_keys"][0]: metric["id"]
    for metric in METRICS
    if metric["stat_category"] == CUSTOM and len(metric["stat_keys"]) == 1
}
# Old objective types that were never counted; kept visible as unsupported.
UNSUPPORTED_LEGACY_TYPES = {"experience_gain", "world_visit", "biome_visit", "advancement"}
# Kept for imports of older code.
KNOWN_OBJECTIVE_TYPES = set(LEGACY_TYPE_TO_METRIC) | UNSUPPORTED_LEGACY_TYPES
KNOWN_REWARD_TYPES = set(rewards.REWARD_TYPES)

# Config keys of a version-2 challenge.
CONFIG_KEYS = (
    "challenge_id", "name", "description", "category", "icon", "difficulty", "template_id", "package_id",
    "status", "exclude_ops", "excluded_profiles", "start_mode", "start_at", "end_mode", "end_at",
    "duration_seconds", "objectives", "winner_mode", "ranking_objective_id", "reward_pool", "login_text",
    "created_at", "updated_at", "legacy",
)
RUNTIME_KEYS = (
    "started_at", "paused_at", "resumed_at", "completed_at", "cancelled_at", "end_reason", "winner_profile_id",
    "winner_profile_ids", "winner_decided_at", "title_awarded", "deactivated_at", "reward_bundle_index", "last_error",
)
# Fields removed in version 2 and their "no effect" default values.
REMOVED_FIELD_DEFAULTS = {
    "participant_mode": {"", "all_known", "all_joining", "opt_in"},
    "selected_profiles": None,
    "tags": None,
    "allow_late_join": {True},
    "merge_linked_accounts": {True},
    "tie_break": {"", "manual_decision", "earliest_completion"},
    "hint": {""},
    "completion_message": {""},
    "join_message": {""},
}
COMPAT_INPUT_KEYS = {"id", "title", "rewards", "_view", "type", "material", "target", "mob", "stat", "world_scope", "count_mode"}
DIFFICULTIES = ("", "leicht", "mittel", "schwer")


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_utc(value):
    if value is None:
        return utc_now()
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


iso = rewards.iso
parse_utc = rewards.parse_iso
format_number = rewards.format_number


def slugify(value, fallback="item"):
    text = str(value or "").strip().lower()
    text = (
        text.replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("ß", "ss")
    )
    text = SAFE_ID.sub("_", text).strip("_")
    return text or fallback


def stable_id(prefix, *parts):
    digest = hashlib.sha1("|".join(str(part or "") for part in parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"


# --------------------------------------------------------------------------- time zones

class EuropeanTz(tzinfo):
    """EU daylight saving rule (last Sunday of March/October, 01:00 UTC).

    Fallback when the host has no tz database (e.g. Windows Python without
    the tzdata package). Production containers use zoneinfo.
    """

    def __init__(self, name, std_hours):
        self._name = name
        self._std = timedelta(hours=std_hours)

    @staticmethod
    def _last_sunday(year, month):
        day = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
        return day - timedelta(days=(day.weekday() + 1) % 7)

    def _transitions(self, year):
        start = datetime.combine(self._last_sunday(year, 3), datetime.min.time()) + timedelta(hours=1)
        end = datetime.combine(self._last_sunday(year, 10), datetime.min.time()) + timedelta(hours=1)
        return start, end

    def _is_dst(self, dt):
        wall = dt.replace(tzinfo=None)
        start, end = self._transitions(wall.year)
        hour = timedelta(hours=1)
        gap_start = start + self._std
        fall_start = end + self._std
        if wall < gap_start:
            return False
        if wall < gap_start + hour:
            return False  # nonexistent wall time: pre-transition offset (fold=0)
        if wall < fall_start:
            return True
        if wall < fall_start + hour:
            return dt.fold == 0  # ambiguous wall time: fold=0 is the first (summer) occurrence
        return False

    def utcoffset(self, dt):
        if dt is None:
            return self._std
        return self._std + (timedelta(hours=1) if self._is_dst(dt) else timedelta(0))

    def dst(self, dt):
        if dt is None:
            return timedelta(0)
        return timedelta(hours=1) if self._is_dst(dt) else timedelta(0)

    def tzname(self, dt):
        return self._name

    def fromutc(self, dt):
        utc = dt.replace(tzinfo=None)
        start, end = self._transitions(utc.year)
        hour = timedelta(hours=1)
        if start <= utc < end:
            return (utc + self._std + hour).replace(tzinfo=self)
        fold = 1 if end <= utc < end + hour else 0
        return (utc + self._std).replace(tzinfo=self, fold=fold)


EU_FALLBACK_ZONES = {
    **{name: 1 for name in (
        "Europe/Berlin", "Europe/Vienna", "Europe/Zurich", "Europe/Paris", "Europe/Amsterdam", "Europe/Brussels",
        "Europe/Luxembourg", "Europe/Rome", "Europe/Madrid", "Europe/Prague", "Europe/Warsaw", "Europe/Copenhagen",
        "Europe/Stockholm", "Europe/Oslo", "Europe/Budapest", "Europe/Bratislava", "Europe/Ljubljana", "CET",
    )},
    **{name: 0 for name in ("Europe/London", "Europe/Lisbon", "Europe/Dublin", "WET")},
    **{name: 2 for name in ("Europe/Helsinki", "Europe/Athens", "Europe/Riga", "Europe/Tallinn", "Europe/Vilnius", "EET")},
}


def configured_tz_name():
    return str(os.environ.get("TZ") or DEFAULT_TZ).strip().lstrip(":") or DEFAULT_TZ


def get_tz(name=None, strict=False):
    tz_name = str(name or configured_tz_name()).strip()
    if tz_name.upper() in {"UTC", "ETC/UTC", "Z", "GMT"}:
        return timezone.utc
    if zoneinfo is not None:
        try:
            return zoneinfo.ZoneInfo(tz_name)
        except Exception:  # missing tz database or unknown key
            pass
    if tz_name in EU_FALLBACK_ZONES:
        return EuropeanTz(tz_name, EU_FALLBACK_ZONES[tz_name])
    if strict:
        raise ValueError(f"Zeitzone '{tz_name}' ist unbekannt.")
    return get_tz(DEFAULT_TZ) if tz_name != DEFAULT_TZ else EuropeanTz(DEFAULT_TZ, 1)


LOCAL_TIME_FORMATS = ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M")


def local_to_utc(text, tz_name=None):
    """Local wall time (configured zone, DST aware) -> UTC. Explicit offsets/Z are honoured."""
    value = str(text or "").strip()
    if not value:
        raise ValueError("Zeit fehlt.")
    if value.endswith("Z") or re.search(r"[+-]\d\d:\d\d$", value):
        parsed = parse_utc(value)
        if parsed is None:
            raise ValueError("Zeit muss im Format JJJJ-MM-TT HH:MM angegeben werden.")
        return parsed
    for fmt in LOCAL_TIME_FORMATS:
        try:
            naive = datetime.strptime(value, fmt)
        except ValueError:
            continue
        return naive.replace(tzinfo=get_tz(tz_name, strict=bool(tz_name))).astimezone(timezone.utc)
    raise ValueError("Zeit muss im Format JJJJ-MM-TT HH:MM angegeben werden.")


WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


def format_local(value, tz_name=None):
    moment = parse_utc(value) if isinstance(value, str) else value
    if moment is None:
        return ""
    local = moment.astimezone(get_tz(tz_name))
    return f"{WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y %H:%M} Uhr"


def format_duration(seconds):
    seconds = int(max(0, seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} T {hours} Std"
    if hours:
        return f"{hours} Std {minutes} Min"
    return f"{max(1, minutes) if seconds else 0} Min"


# --------------------------------------------------------------------------- paths, locking, io

def data_paths(data_dir):
    data = Path(data_dir)
    root = data / "challenges"
    return {
        "root": root,
        "data": data,
        "profiles": root / "player-profiles.json",
        "challenges": root / "challenge-definitions.json",
        "progress": root / "challenge-progress.json",
        "events": root / "challenge-events.jsonl",
        "history": root / "challenge-history.json",
        "titles": root / "challenge-titles.json",
        "rewards": root / "challenge-rewards.json",
        "lock": root / ".challenge-state.lock",
        "ops": data / "ops.json",
        "usercache": data / "usercache.json",
    }


def _paths_root(paths):
    return Path(paths.get("root") or Path(paths["challenges"]).parent)


_THREAD_LOCK = threading.RLock()
_LOCAL = threading.local()


def _acquire_file_lock(handle):
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return
    if msvcrt is not None:  # pragma: no cover - Windows development host
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError:
                time.sleep(0.05)


def _release_file_lock(handle):
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return
    if msvcrt is not None:  # pragma: no cover
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextlib.contextmanager
def state_lock(paths):
    """Exclusive lock across processes (poller, scheduler, UI); re-entrant per thread."""
    root = _paths_root(paths)
    root.mkdir(parents=True, exist_ok=True)
    key = str(root.resolve())
    with _THREAD_LOCK:
        held = getattr(_LOCAL, "held", None)
        if held is None:
            held = _LOCAL.held = {}
        entry = held.get(key)
        if entry:
            entry[1] += 1
            try:
                yield
            finally:
                entry[1] -= 1
            return
        handle = open(paths.get("lock") or root / ".challenge-state.lock", "a+b")
        try:
            _acquire_file_lock(handle)
            held[key] = [handle, 1]
            try:
                yield
            finally:
                held.pop(key, None)
                _release_file_lock(handle)
        finally:
            handle.close()


def read_json(path, default):
    source = Path(path)
    if not source.is_file():
        return copy.deepcopy(default)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(default)
    return data if isinstance(data, type(default)) else copy.deepcopy(default)


def atomic_write_json(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    os.replace(tmp, target)


def append_event(paths, event):
    payload = dict(event)
    payload.setdefault("timestamp", now_iso())
    payload.setdefault("event_id", str(uuid.uuid4()))
    paths["events"].parent.mkdir(parents=True, exist_ok=True)
    with paths["events"].open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    return payload


# --------------------------------------------------------------------------- accounts and profiles

def account_platform(account):
    platform = str(account.get("platform") or "").strip().lower()
    if platform in {"java", "bedrock"}:
        return platform
    name = str(account.get("server_name") or account.get("name") or account.get("display_name") or "")
    return "bedrock" if name.startswith(".") else "java"


def account_name(account):
    return str(account.get("server_name") or account.get("name") or account.get("display_name") or "").strip()


def account_uuid(account):
    return str(account.get("uuid") or "").strip().lower()


def account_key(account):
    platform = account_platform(account)
    uuid_value = account_uuid(account)
    name = account_name(account)
    if uuid_value:
        return f"{platform}:{uuid_value}"
    return f"{platform}:name:{slugify(name, 'unknown')}"


def normalize_account(account):
    name = account_name(account)
    platform = account_platform(account)
    return {
        "key": account_key(account),
        "platform": platform,
        "uuid": account_uuid(account),
        "name": name,
        "display_name": str(account.get("display_name") or name).strip(),
        "server_name": str(account.get("server_name") or name).strip(),
        "last_login": str(account.get("last_logon") or account.get("last_login") or ""),
        "online": str(account.get("status") or "").startswith("online") or bool(account.get("connected")),
        "client": str(account.get("client") or ""),
    }


def profile_id_for_display(display_name):
    return f"profile_{slugify(display_name, 'player')}"


def load_profiles(paths):
    ensure_migrated(paths)
    data = read_json(paths["profiles"], {"version": STATE_VERSION, "schema_version": SCHEMA_VERSION, "profiles": []})
    profiles = data.get("profiles") if isinstance(data.get("profiles"), list) else []
    data["profiles"] = profiles
    return data


def save_profiles(paths, data):
    data["version"] = STATE_VERSION
    data["schema_version"] = SCHEMA_VERSION
    atomic_write_json(paths["profiles"], data)


def profile_index(profile_data):
    by_id = {}
    by_account = {}
    for profile in profile_data.get("profiles") or []:
        profile_id = str(profile.get("profile_id") or "")
        if profile_id:
            by_id[profile_id] = profile
        for account in profile.get("accounts") or []:
            key = account.get("key") or account_key(account)
            by_account[key] = profile
    return by_id, by_account


def ensure_profiles_for_accounts(paths, accounts):
    with state_lock(paths):
        profile_data = load_profiles(paths)
        by_id, by_account = profile_index(profile_data)
        changed = False
        for raw in accounts or []:
            account = normalize_account(raw)
            if not account["name"]:
                continue
            existing = by_account.get(account["key"])
            if existing:
                for stored in existing.get("accounts") or []:
                    if (stored.get("key") or account_key(stored)) == account["key"]:
                        updates = {k: v for k, v in account.items() if v not in {"", None}}
                        if any(stored.get(k) != v for k, v in updates.items()):
                            stored.update(updates)
                            changed = True
                        break
                continue
            display_name = account["display_name"] or account["name"]
            profile_id = profile_id_for_display(display_name)
            if profile_id in by_id:
                profile_id = stable_id("profile", account["key"])
            profile = {
                "profile_id": profile_id,
                "display_name": display_name.lstrip(".") or display_name,
                "accounts": [account],
                "tags": [],
                "birthday": "",
                "current_title": "",
                "challenge_settings": {"enabled": True, "external_progress_enabled": False},
                "created_at": now_iso(),
                "updated_at": now_iso(),
            }
            profile_data["profiles"].append(profile)
            by_id[profile_id] = profile
            by_account[account["key"]] = profile
            changed = True
        if changed:
            save_profiles(paths, profile_data)
        return profile_data


def profile_for_account(paths, account):
    profile_data = ensure_profiles_for_accounts(paths, [account])
    _by_id, by_account = profile_index(profile_data)
    return by_account.get(account_key(normalize_account(account)))


def link_accounts(paths, account_keys, display_name=""):
    keys = [str(key or "").strip() for key in account_keys if str(key or "").strip()]
    if len(set(keys)) < 2:
        raise ValueError("Mindestens zwei Accounts auswaehlen.")
    with state_lock(paths):
        profile_data = load_profiles(paths)
        by_id, by_account = profile_index(profile_data)
        accounts = []
        source_profiles = []
        for key in keys:
            profile = by_account.get(key)
            if not profile:
                raise ValueError(f"Account nicht gefunden: {key}")
            if profile not in source_profiles:
                source_profiles.append(profile)
            for account in profile.get("accounts") or []:
                if (account.get("key") or account_key(account)) == key:
                    accounts.append(account)
        if not accounts:
            raise ValueError("Keine Accounts gefunden.")
        target = source_profiles[0]
        merged_accounts = []
        seen = set()
        for profile in source_profiles:
            for account in profile.get("accounts") or []:
                key = account.get("key") or account_key(account)
                if key not in seen:
                    account["key"] = key
                    merged_accounts.append(account)
                    seen.add(key)
        target["accounts"] = merged_accounts
        if display_name:
            target["display_name"] = str(display_name).strip()
        target.setdefault("challenge_settings", {"enabled": True, "external_progress_enabled": False})
        target["updated_at"] = now_iso()
        remove_ids = {profile.get("profile_id") for profile in source_profiles[1:]}
        profile_data["profiles"] = [profile for profile in profile_data.get("profiles") or [] if profile.get("profile_id") not in remove_ids]
        save_profiles(paths, profile_data)
        append_event(paths, {"type": "accounts_linked", "profile_id": target.get("profile_id"), "account_keys": sorted(seen)})
        return target


def unlink_account(paths, account_key_value):
    key = str(account_key_value or "").strip()
    with state_lock(paths):
        profile_data = load_profiles(paths)
        _by_id, by_account = profile_index(profile_data)
        profile = by_account.get(key)
        if not profile:
            raise ValueError("Account nicht gefunden.")
        accounts = profile.get("accounts") or []
        if len(accounts) <= 1:
            raise ValueError("Ein einzelner Account ist bereits ein eigenes Profil.")
        moved = None
        profile["accounts"] = []
        for account in accounts:
            current_key = account.get("key") or account_key(account)
            if current_key == key:
                moved = account
            else:
                profile["accounts"].append(account)
        if not moved:
            raise ValueError("Account nicht gefunden.")
        new_profile = {
            "profile_id": stable_id("profile", key, time.time()),
            "display_name": (moved.get("display_name") or moved.get("name") or key).lstrip("."),
            "accounts": [moved],
            "tags": [],
            "birthday": "",
            "current_title": "",
            "challenge_settings": {"enabled": True, "external_progress_enabled": False},
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        profile["updated_at"] = now_iso()
        profile_data["profiles"].append(new_profile)
        save_profiles(paths, profile_data)
        append_event(paths, {"type": "account_unlinked", "from_profile_id": profile.get("profile_id"), "profile_id": new_profile["profile_id"], "account_key": key})
        return new_profile


def update_profile(paths, profile_id, updates):
    with state_lock(paths):
        profile_data = load_profiles(paths)
        by_id, _by_account = profile_index(profile_data)
        profile = by_id.get(str(profile_id or ""))
        if not profile:
            raise ValueError("Profil nicht gefunden.")
        for key in ("display_name", "birthday", "current_title"):
            if key in updates:
                profile[key] = str(updates.get(key) or "").strip()
        if "tags" in updates:
            profile["tags"] = [slugify(tag, tag) for tag in re.split(r"[,;\s]+", str(updates.get("tags") or "")) if tag.strip()]
        settings = profile.setdefault("challenge_settings", {})
        for key in ("enabled", "external_progress_enabled"):
            if key in updates:
                settings[key] = bool(updates.get(key))
        profile["updated_at"] = now_iso()
        save_profiles(paths, profile_data)
        return profile


# --------------------------------------------------------------------------- load/save

def _empty_progress():
    return {
        "version": STATE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "progress": {},
        "processed_events": [],
        "reward_grants": [],
        "stat_snapshots": {},
        "seq": 0,
        "login_notified": {},
    }


def load_challenges(paths):
    ensure_migrated(paths)
    data = read_json(paths["challenges"], {"version": STATE_VERSION, "schema_version": SCHEMA_VERSION, "challenges": []})
    data["challenges"] = [item for item in data.get("challenges") or [] if isinstance(item, dict)] if isinstance(data.get("challenges"), list) else []
    return data


def save_challenges(paths, data):
    data["version"] = STATE_VERSION
    data["schema_version"] = SCHEMA_VERSION
    atomic_write_json(paths["challenges"], data)


def load_progress(paths):
    ensure_migrated(paths)
    data = read_json(paths["progress"], _empty_progress())
    for key, default in _empty_progress().items():
        if not isinstance(data.get(key), type(default)):
            data[key] = copy.deepcopy(default)
    return data


def save_progress(paths, data):
    data["version"] = STATE_VERSION
    data["schema_version"] = SCHEMA_VERSION
    data["processed_events"] = list(dict.fromkeys(data.get("processed_events") or []))[-10000:]
    atomic_write_json(paths["progress"], data)


def load_history(paths):
    ensure_migrated(paths)
    data = read_json(paths["history"], {"version": STATE_VERSION, "schema_version": SCHEMA_VERSION, "completed": []})
    if not isinstance(data.get("completed"), list):
        data["completed"] = []
    return data


def save_history(paths, data):
    data["version"] = STATE_VERSION
    data["schema_version"] = SCHEMA_VERSION
    atomic_write_json(paths["history"], data)


def load_titles(paths):
    ensure_migrated(paths)
    data = read_json(paths["titles"], {"version": STATE_VERSION, "schema_version": SCHEMA_VERSION, "titles": {}, "holders": {}, "rotations": []})
    for key, default in (("titles", {}), ("holders", {}), ("rotations", [])):
        if not isinstance(data.get(key), type(default)):
            data[key] = default
    return data


def save_titles(paths, data):
    data["version"] = STATE_VERSION
    data["schema_version"] = SCHEMA_VERSION
    atomic_write_json(paths["titles"], data)


def load_reward_state(paths):
    return rewards.normalize_state(read_json(paths["rewards"], rewards.empty_state()))


def save_reward_state(paths, state):
    state["schema_version"] = SCHEMA_VERSION
    atomic_write_json(paths["rewards"], state)


# --------------------------------------------------------------------------- numbers and units

def normalize_unit(value):
    text = str(value or "").strip()
    if text in UNITS:
        return text
    return UNIT_ALIASES.get(text.lower(), text)


def parse_number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    text = str(value).strip().replace(" ", "").replace("\u00a0", "")
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "")
    if not re.fullmatch(r"-?\d+(\.\d+)?", text):
        return None
    number = float(text)
    return int(number) if number.is_integer() else number


def clean_number(value, decimals):
    rounded = round(float(value), decimals)
    return int(rounded) if float(rounded).is_integer() else rounded


def to_internal(value, unit):
    return int(round(float(value) * UNITS[unit]["factor"]))


def from_internal(raw_value, unit, decimals=None):
    spec = UNITS.get(unit) or UNITS["Rohwert"]
    places = spec["decimals"] if decimals is None else decimals
    return clean_number(int(raw_value or 0) / spec["factor"], places if spec["factor"] > 1 else 0)


def quantity_text(raw_value, unit):
    return f"{format_number(from_internal(raw_value, unit, 1 if UNITS.get(unit, {}).get('factor', 1) > 1 else 0))} {unit}"


# --------------------------------------------------------------------------- objectives

def normalize_material(value):
    return rewards.normalize_namespaced(value)


def normalize_objective(raw, index=1, previous=None):
    raw = raw if isinstance(raw, dict) else {}
    previous = previous if isinstance(previous, dict) else None
    legacy = dict(raw.get("legacy") or {}) if isinstance(raw.get("legacy"), dict) else {}
    legacy_type = str(raw.get("type") or "").strip()
    metric_id = str(raw.get("metric") or "").strip()
    raw_material = raw.get("material") or raw.get("mob") or raw.get("stat") or ""
    if not metric_id:
        legacy_type = legacy_type or "block_break"
        if legacy_type in UNSUPPORTED_LEGACY_TYPES:
            metric_id = "unsupported"
            legacy["legacy_type"] = legacy_type
        elif legacy_type == "minecraft_stat" and normalize_material(raw_material) in CUSTOM_KEY_TO_METRIC:
            metric_id = CUSTOM_KEY_TO_METRIC[normalize_material(raw_material)]
        else:
            metric_id = LEGACY_TYPE_TO_METRIC.get(legacy_type, legacy_type)
    metric = METRICS_BY_ID.get(metric_id)
    material = normalize_material(raw_material) if (metric is None or metric["requires_material"]) else ""
    if metric_id == "unsupported" and raw_material:
        material = normalize_material(raw_material)
    family = metric["family"] if metric else "raw"
    unit = normalize_unit(raw.get("target_unit"))
    value = parse_number(raw.get("target_value"))
    raw_target = rewards.strict_int(raw.get("target")) if raw.get("target") not in (None, "") else None
    label = str(raw.get("id") or raw.get("name") or metric_id or f"objective_{index}")
    world_scope = str(raw.get("world_scope") or "all").strip()
    if world_scope in {"", "*"}:
        world_scope = "all"
    if unit and (unit not in UNITS or UNITS[unit]["family"] != family):
        # Explicit but unsuitable unit: keep it so validation reports it, never guess a replacement.
        return {
            "id": slugify(label, f"objective_{index}"),
            "name": rewards.safe_display(raw.get("name") or default_objective_name(metric_id, material), 60),
            "metric": metric_id,
            "material": material,
            "target_value": value if value is not None else (raw_target or 0),
            "target_unit": unit,
            "target": 0,
            "world_scope": world_scope,
            **({"legacy": legacy} if legacy else {}),
        }
    if value is None and raw_target is not None:
        # Old payload without human value: keep meaning (raw unit) or the previous unit.
        prev_unit = (previous or {}).get("target_unit")
        if prev_unit in UNITS and UNITS[prev_unit]["family"] == family:
            unit = prev_unit
        unit = unit or FAMILY_RAW_UNIT[family]
        value = clean_number(raw_target / UNITS[unit]["factor"], UNITS[unit]["decimals"])
    elif value is not None:
        unit = unit or (metric["display_unit"] if metric else FAMILY_RAW_UNIT[family])
        if raw_target is not None and raw_target != to_internal(value, unit):
            value = clean_number(raw_target / UNITS[unit]["factor"], UNITS[unit]["decimals"])
    else:
        unit = unit or (metric["display_unit"] if metric else FAMILY_RAW_UNIT[family])
    if value is not None:
        value = clean_number(value, UNITS[unit]["decimals"])
    count_mode = str(raw.get("count_mode") or "challenge_delta").strip()
    if count_mode != "challenge_delta":
        legacy["count_mode"] = count_mode
    objective = {
        "id": slugify(label, f"objective_{index}"),
        "name": rewards.safe_display(raw.get("name") or default_objective_name(metric_id, material), 60),
        "metric": metric_id,
        "material": material,
        "target_value": value if value is not None else 0,
        "target_unit": unit,
        "target": to_internal(value, unit) if value is not None and value > 0 else 0,
        "world_scope": world_scope,
    }
    if legacy:
        objective["legacy"] = legacy
    return objective


def default_objective_name(metric_id, material=""):
    metric = METRICS_BY_ID.get(metric_id)
    base = metric["name"] if metric else str(metric_id or "Ziel")
    short = str(material or "").split(":", 1)[-1].replace("_", " ")
    return f"{base}: {short}" if short else base


def display_objective(objective):
    """Canonical UI units; conversion is shared with normalization and statistics."""
    result = copy.deepcopy(objective)
    spec = UNITS.get(result.get("target_unit"))
    if not spec:
        return result  # Keep invalid legacy units visible for validation.
    family = spec["family"]
    unit = {"distance": "m", "time": "min"}.get(family, result["target_unit"])
    result["target_unit"] = unit
    result["target_value"] = from_internal(result["target"], unit)
    return result


def objective_target_text(objective):
    return f"{format_number(objective.get('target_value') or 0)} {objective.get('target_unit') or ''}".strip()


def objective_text(objective):
    return f"{objective.get('name') or objective.get('id')}: {objective_target_text(objective)}"


# --------------------------------------------------------------------------- challenge model

def legacy_title_text(title):
    clean = re.sub(r"[^\w .:+#/-]", "", str(title or "")).strip()
    return clean[:32]


def legacy_reward_pool(title):
    """Explicit form of the effects that used to be hard-wired for a unique winner."""
    bundle = []
    clean = legacy_title_text(title)
    if clean and not rewards.validate_reward({"type": "title", "title": clean}):
        bundle.append({"type": "title", "title": clean})
    bundle.append({"type": "temp_perk", "perk": "fly", "days": 7})
    bundle.append({"type": "temp_perk", "perk": "winner_group", "days": 7})
    bundle.append({"type": "announcement", "text": rewards.DEFAULT_ANNOUNCEMENT})
    return {"selection": "fixed", "rotation_key": "", "bundles": [bundle]}


def _set_pool_title(pool, title):
    clean = legacy_title_text(title)
    if not clean:
        return pool
    pool = copy.deepcopy(pool)
    bundles = pool.setdefault("bundles", [])
    if not bundles:
        bundles.append([])
    for reward in bundles[0]:
        if reward.get("type") == "title":
            reward["title"] = clean
            return pool
    bundles[0].insert(0, {"type": "title", "title": clean})
    return pool


def _removed_value_matters(key, value):
    defaults = REMOVED_FIELD_DEFAULTS.get(key)
    if value in (None, "", [], {}):
        return False
    if defaults is None:
        return True
    return value not in defaults


def normalize_challenge(raw, previous=None, v1_defaults=False):
    """Normalize any challenge payload (v2, v1 file data, old UI form) to schema version 2."""
    raw = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    previous = previous if isinstance(previous, dict) else {}
    is_view = raw.pop("_view", "") == "compat_v1"
    legacy = copy.deepcopy(previous.get("legacy") or {})
    if isinstance(raw.get("legacy"), dict):
        legacy.update(raw.get("legacy"))
    name = rewards.safe_display(raw.get("name"), 80)
    challenge_id = str(raw.get("challenge_id") or raw.get("id") or "").strip()
    if not challenge_id:
        challenge_id = f"{slugify(name, 'challenge')}_{time.strftime('%Y_%W', time.gmtime())}"
    objectives = raw.get("objectives") if isinstance(raw.get("objectives"), list) else []
    if not objectives:
        objectives = [raw]
    previous_objectives = {item.get("id"): item for item in previous.get("objectives") or [] if isinstance(item, dict)}
    normalized_objectives = []
    for idx, item in enumerate(objectives):
        item = item if isinstance(item, dict) else {}
        if is_view and item.get("metric"):
            item = {k: v for k, v in item.items() if k != "type"}
        prev = previous_objectives.get(slugify(item.get("id") or item.get("name") or "", ""))
        normalized_objectives.append(normalize_objective(item, idx + 1, prev))
    # Rewards: explicit pool (v2) > old list/title (v1, old UI) > previous pool.
    if isinstance(raw.get("reward_pool"), dict):
        pool = rewards.normalize_pool(raw.get("reward_pool"))
    elif previous.get("reward_pool") is not None:
        pool = copy.deepcopy(previous.get("reward_pool"))
        if str(raw.get("title") or "").strip():
            pool = _set_pool_title(pool, raw.get("title"))
    else:
        title = str(raw.get("title") or "").strip()
        old_rewards = raw.get("rewards") if isinstance(raw.get("rewards"), list) and not is_view else []
        kept = []
        for reward in old_rewards:
            if not isinstance(reward, dict):
                continue
            if reward.get("type") == "rotating_challenge_title" and not title:
                title = str(reward.get("title") or "").strip()
                continue
            if reward.get("type") == "rotating_challenge_title":
                continue
            marked = copy.deepcopy(reward)
            marked["unsupported"] = True
            marked["hinweis"] = "nicht unterstützt (hatte bisher keine Wirkung)"
            kept.append(marked)
        if kept:
            legacy.setdefault("rewards", []).extend(kept)
        pool = legacy_reward_pool(title or name)
    for key in REMOVED_FIELD_DEFAULTS:
        # Migration keeps every removed field; ordinary saves only keep non-default values.
        if key in raw and (v1_defaults or _removed_value_matters(key, raw.get(key))):
            legacy[key] = copy.deepcopy(raw.get(key))
    for key, value in raw.items():
        if key in CONFIG_KEYS or key in RUNTIME_KEYS or key in REMOVED_FIELD_DEFAULTS or key in COMPAT_INPUT_KEYS:
            continue
        if key in {"version", "schema_version", "final_progress", "archived_at", "archive_reason", "metric", "target_value", "target_unit"}:
            continue
        if value not in (None, "", [], {}):
            legacy[key] = copy.deepcopy(value)
    login_text = raw.get("login_text")
    if login_text is None and raw.get("join_message"):
        login_text = raw.get("join_message")
    # Neue Challenges nehmen OPs standardmäßig teil; v1-Migration (False) bleibt gleich.
    exclude_default = previous.get("exclude_ops", False)
    try:
        duration = int(float(raw.get("duration_seconds") or 0))
    except (TypeError, ValueError):
        duration = 0
    ranking = str(raw.get("ranking_objective_id") or "").strip()
    if not ranking or ranking not in {item["id"] for item in normalized_objectives}:
        ranking = normalized_objectives[0]["id"] if normalized_objectives else ""
    status = str(raw.get("status") or previous.get("status") or "planned").strip()
    challenge = {
        "challenge_id": slugify(challenge_id, "challenge"),
        "name": name,
        "description": rewards.safe_display(raw.get("description"), 300),
        "category": rewards.safe_display(raw.get("category") or previous.get("category") or "general", 40),
        "icon": rewards.safe_display(raw.get("icon") or previous.get("icon") or "mdi:trophy", 40),
        "difficulty": str(raw.get("difficulty") if raw.get("difficulty") is not None else previous.get("difficulty") or "").strip(),
        "template_id": str(raw.get("template_id") if raw.get("template_id") is not None else previous.get("template_id") or "").strip(),
        "package_id": str(raw.get("package_id") if raw.get("package_id") is not None else previous.get("package_id") or "").strip(),
        "status": status if status in STATUSES else "draft",
        "exclude_ops": bool(raw.get("exclude_ops", exclude_default)),
        "excluded_profiles": [str(item).strip() for item in raw.get("excluded_profiles") or previous.get("excluded_profiles") or [] if str(item).strip()],
        "start_mode": str(raw.get("start_mode") or "manual").strip(),
        "start_at": _normalize_time_field(raw.get("start_at")),
        "end_mode": str(raw.get("end_mode") or "manual").strip(),
        "end_at": _normalize_time_field(raw.get("end_at")),
        "duration_seconds": duration,
        "objectives": normalized_objectives,
        "winner_mode": str(raw.get("winner_mode") or "first_completion").strip(),
        "ranking_objective_id": ranking,
        "reward_pool": pool,
        "login_text": str(login_text if login_text is not None else previous.get("login_text") or "").strip(),
        "created_at": str(raw.get("created_at") or previous.get("created_at") or now_iso()),
        "updated_at": now_iso(),
    }
    if status not in STATUSES:
        legacy["status"] = status
    if legacy:
        challenge["legacy"] = legacy
    return challenge


def _normalize_time_field(value):
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = parse_utc(text)
    return iso(parsed) if parsed else text


def compat_view(challenge):
    """Copy with the derived fields the pre-v2 UI reads (objective type, rewards list). Never stored."""
    if not challenge:
        return challenge
    view = copy.deepcopy(challenge)
    view["_view"] = "compat_v1"
    for objective in view.get("objectives") or []:
        metric = METRICS_BY_ID.get(objective.get("metric"))
        if metric and metric["legacy_type"]:
            objective["type"] = metric["legacy_type"]
        elif metric and metric["stat_category"] == CUSTOM and len(metric["stat_keys"]) == 1:
            objective["type"] = "minecraft_stat"
            objective["material"] = metric["stat_keys"][0]
        else:
            objective["type"] = str((objective.get("legacy") or {}).get("legacy_type") or objective.get("metric") or "")
    title = title_for_challenge(challenge)
    view["rewards"] = [{"type": "rotating_challenge_title", "title": title}] if title else []
    return view


def validate_challenge(challenge, profiles=None, worlds=None):
    worlds = worlds or []
    errors = []
    warnings = []
    field_errors = {}

    def error(field, message):
        errors.append(message)
        field_errors.setdefault(field, message)

    name = str(challenge.get("name") or "")
    if not name or len(name) > 60 or rewards.has_forbidden_chars(name):
        error("name", "Name: Bitte 1 bis 60 Zeichen angeben (ohne Zeilenumbrüche oder §).")
    if not CHALLENGE_ID_RE.fullmatch(str(challenge.get("challenge_id") or "")):
        error("challenge_id", "ID: nur Kleinbuchstaben, Ziffern und _ (1 bis 64 Zeichen).")
    if not challenge.get("description"):
        warnings.append("Beschreibung fehlt.")
    if challenge.get("difficulty") not in DIFFICULTIES:
        error("difficulty", "Schwierigkeit muss leicht, mittel oder schwer sein.")
    objectives = challenge.get("objectives") or []
    if not objectives:
        error("objectives", "Ziele: Mindestens ein Ziel ist erforderlich.")
    if len(objectives) > MAX_OBJECTIVES:
        error("objectives", f"Ziele: höchstens {MAX_OBJECTIVES} Ziele je Challenge.")
    seen_ids = set()
    known_worlds = {str(item.get("folder") or item.get("id") or "").lower() if isinstance(item, dict) else str(item).lower() for item in worlds}
    for index, objective in enumerate(objectives, start=1):
        label = f"Ziel {index} ({objective.get('name') or objective.get('id')})"
        field = f"objectives.{index - 1}"
        if objective.get("id") in seen_ids:
            error(f"{field}.id", f"{label}: Ziel-ID '{objective.get('id')}' ist doppelt.")
        seen_ids.add(objective.get("id"))
        metric = METRICS_BY_ID.get(objective.get("metric"))
        if objective.get("metric") == "unsupported":
            legacy_type = (objective.get("legacy") or {}).get("legacy_type") or "?"
            error(f"{field}.metric", f"{label}: Typ '{legacy_type}' wird nicht gezählt. Bitte durch eine zählbare Metrik ersetzen.")
            continue
        if metric is None:
            error(f"{field}.metric", f"{label}: Metrik '{objective.get('metric')}' ist unbekannt.")
            continue
        material = str(objective.get("material") or "")
        if metric["requires_material"]:
            if not material:
                example = {"block": "minecraft:stone", "item": "minecraft:bread", "entity": "minecraft:zombie", "custom_stat": "minecraft:jump"}[metric["material_kind"]]
                error(f"{field}.material", f"{label}: Material fehlt (z. B. {example}).")
            elif not MATERIAL_RE.fullmatch(material):
                error(f"{field}.material", f"{label}: Material '{material}' ist keine gültige Minecraft-ID.")
        unit = objective.get("target_unit")
        if unit not in metric["units"]:
            error(f"{field}.target_unit", f"{label}: Einheit '{unit or '-'}' passt nicht (erlaubt: {', '.join(metric['units'])}).")
        else:
            spec = UNITS[unit]
            value = objective.get("target_value")
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < spec["min"] or value > spec["max"] or int(objective.get("target") or 0) < 1:
                error(
                    f"{field}.target_value",
                    f"{label}: Zielwert muss zwischen {format_number(spec['min'])} und {format_number(spec['max'])} {unit} liegen.",
                )
        scope = str(objective.get("world_scope") or "all")
        if scope != "all":
            if not WORLD_SCOPE_RE.fullmatch(scope) or scope.startswith(".") or "/" in scope:
                error(f"{field}.world_scope", f"{label}: Weltname '{scope}' ist ungültig.")
            elif known_worlds and scope.lower() not in known_worlds:
                error(f"{field}.world_scope", f"{label}: Welt '{scope}' ist unbekannt.")
    winner_mode = challenge.get("winner_mode")
    if winner_mode not in KNOWN_WINNER_MODES:
        error("winner_mode", "Gewinnerlogik: unbekannter Wert. Erlaubt: first_completion, highest_value_at_end, individual_completion.")
    if winner_mode == "highest_value_at_end" and challenge.get("ranking_objective_id") not in seen_ids:
        error("ranking_objective_id", "Gewinnerlogik: Ranking-Ziel fehlt oder existiert nicht.")
    if challenge.get("end_mode") == "first_completion" and winner_mode == "highest_value_at_end":
        error("end_mode", "Ende: 'Erster Abschluss' passt nicht zu 'Höchster Wert bei Ablauf'.")
    start_mode = challenge.get("start_mode")
    if start_mode not in START_MODES:
        error("start_mode", "Start: erlaubt sind manual, immediate oder scheduled.")
    start_at = parse_utc(challenge.get("start_at")) if challenge.get("start_at") else None
    if start_mode == "scheduled" and not start_at:
        error("start_at", "Start: Geplanter Start braucht eine gültige Startzeit.")
    end_mode = challenge.get("end_mode")
    if end_mode not in END_MODES:
        error("end_mode", "Ende: erlaubt sind manual, scheduled, duration oder first_completion.")
    end_at = parse_utc(challenge.get("end_at")) if challenge.get("end_at") else None
    if end_mode == "scheduled":
        if not end_at:
            error("end_at", "Ende: Geplantes Ende braucht eine gültige Endzeit.")
        elif start_at and end_at <= start_at:
            error("end_at", "Ende: Endzeit muss nach der Startzeit liegen.")
    if end_mode == "duration":
        duration = int(challenge.get("duration_seconds") or 0)
        if duration < DURATION_MIN_SECONDS or duration > DURATION_MAX_SECONDS:
            error("duration_seconds", "Ende: Dauer muss zwischen 1 Minute und 365 Tagen liegen.")
    pool = challenge.get("reward_pool") or {}
    for message in rewards.validate_pool(pool):
        error("reward_pool", message)
    if not pool.get("bundles"):
        warnings.append("Keine Belohnung festgelegt.")
    login_text = str(challenge.get("login_text") or "")
    if len(login_text) > 160 or rewards.has_forbidden_chars(login_text):
        error("login_text", "Login-Text: höchstens 160 Zeichen, ohne Zeilenumbrüche, Steuerzeichen oder §.")
    if (challenge.get("legacy") or {}).get("rewards"):
        warnings.append("Alte Belohnungen (z. B. Befehlsvorlagen) werden nicht mehr ausgeführt; sie stehen im legacy-Block.")
    return {
        "valid": not errors,
        "status": "valid" if not errors and not warnings else ("warning" if not errors else "invalid"),
        "errors": errors,
        "warnings": warnings,
        "field_errors": field_errors,
    }


# --------------------------------------------------------------------------- participants

def load_ops(paths):
    ops_path = paths.get("ops") or Path(paths["root"]).parent / "ops.json"
    data = read_json(ops_path, [])
    names = set()
    uuids = set()
    for entry in data:
        if not isinstance(entry, dict):
            continue
        if entry.get("uuid"):
            uuids.add(str(entry.get("uuid")).strip().lower())
        if entry.get("name"):
            names.add(str(entry.get("name")).strip().lower())
    return {"uuids": uuids, "names": names}


def profile_is_op(profile, ops):
    for account in profile.get("accounts") or []:
        if account_uuid(account) and account_uuid(account) in ops["uuids"]:
            return True
        for key in ("name", "server_name"):
            if str(account.get(key) or "").strip().lower() in ops["names"] and str(account.get(key) or "").strip():
                return True
    return False


def exclusion_reason(challenge, profile, ops):
    if (profile.get("challenge_settings") or {}).get("enabled") is False:
        return "disabled"
    if profile.get("profile_id") in set(challenge.get("excluded_profiles") or []):
        return "excluded"
    if challenge.get("exclude_ops") and profile_is_op(profile, ops):
        return "op"
    return ""


def participant_profiles(challenge, profiles, ops=None):
    ops = ops or {"uuids": set(), "names": set()}
    return [profile for profile in profiles if profile.get("profile_id") and not exclusion_reason(challenge, profile, ops)]


def new_progress_row(challenge, profile_id, now):
    return {
        "challenge_id": challenge.get("challenge_id"),
        "profile_id": profile_id,
        "status": "active",
        "joined_at": iso(now),
        "started_at": challenge.get("started_at") or iso(now),
        "completed_at": "",
        "completed_seq": 0,
        "progress": {
            objective["id"]: {"current": 0, "target": int(objective.get("target") or 0), "completed": False, "reached_at": "", "reached_seq": 0}
            for objective in challenge.get("objectives") or []
        },
    }


def ensure_participants(progress, challenge, profiles, ops, now):
    """Auto participation with late join; rows of excluded profiles are kept but flagged."""
    rows = progress["progress"].setdefault(challenge["challenge_id"], {})
    changed = False
    for profile in profiles:
        profile_id = str(profile.get("profile_id") or "")
        if not profile_id:
            continue
        reason = exclusion_reason(challenge, profile, ops)
        row = rows.get(profile_id)
        if reason:
            if row is not None and row.get("excluded") != reason:
                row["excluded"] = reason
                changed = True
            continue
        if row is None:
            rows[profile_id] = new_progress_row(challenge, profile_id, now)
            changed = True
        elif row.get("excluded"):
            row.pop("excluded", None)
            changed = True
    return changed


# --------------------------------------------------------------------------- progress

def profile_progress_complete(payload):
    return bool(payload.get("progress")) and all((item.get("completed") is True) for item in (payload.get("progress") or {}).values())


def next_seq(progress):
    progress["seq"] = int(progress.get("seq") or 0) + 1
    return progress["seq"]


def refresh_row_status(progress, row, now):
    if profile_progress_complete(row):
        if row.get("status") != "completed":
            row["status"] = "completed"
            row["completed_at"] = iso(now)
            row["completed_seq"] = next_seq(progress)
    else:
        row["status"] = "active"
        row["completed_at"] = ""
        row["completed_seq"] = 0


def apply_amount(progress, challenge, row, objective_id, amount, now):
    entry = (row.get("progress") or {}).get(objective_id)
    if entry is None or amount <= 0:
        return False
    target = int(entry.get("target") or 0)
    current = int(entry.get("current") or 0)
    new_value = current + int(amount)
    if challenge.get("winner_mode") != "highest_value_at_end":
        new_value = min(target, new_value)
    if new_value == current:
        return False
    entry["current"] = new_value
    entry["reached_at"] = iso(now)
    entry["reached_seq"] = next_seq(progress)
    entry["completed"] = target > 0 and new_value >= target
    refresh_row_status(progress, row, now)
    return True


def note_provisional_winner(challenge, progress):
    if challenge.get("winner_mode") != "first_completion" or challenge.get("winner_profile_id"):
        return False
    winners = decide_winners(challenge, progress)
    if winners:
        challenge["winner_profile_id"] = winners[0]
        row = progress["progress"][challenge["challenge_id"]][winners[0]]
        challenge["winner_decided_at"] = row.get("completed_at") or now_iso()
        return True
    return False


def first_completion_reached(challenge, progress):
    rows = (progress.get("progress") or {}).get(challenge.get("challenge_id")) or {}
    return any(profile_progress_complete(row) and not row.get("excluded") for row in rows.values())


def _find(challenges, challenge_id):
    for challenge in challenges.get("challenges") or []:
        if challenge.get("challenge_id") == challenge_id:
            return challenge
    return None


def record_progress_event(paths, event, now=None):
    now = to_utc(now)
    event_id = str(event.get("event_id") or "")
    if not event_id:
        raise ValueError("event_id fehlt.")
    with state_lock(paths):
        progress = load_progress(paths)
        if event_id in set(progress.get("processed_events") or []):
            return {"recorded": False, "duplicate": True}
        challenge_id = str(event.get("challenge_id") or "")
        profile_id = str(event.get("profile_id") or "")
        objective_id = str(event.get("objective_id") or "")
        amount = rewards.strict_int(event.get("amount"))
        if amount is None or amount <= 0:
            raise ValueError("amount muss groesser als 0 sein.")
        challenges = load_challenges(paths)
        challenge = _find(challenges, challenge_id)
        if not challenge or challenge.get("status") != "active":
            raise ValueError("Challenge ist nicht aktiv.")
        rows = progress["progress"].setdefault(challenge_id, {})
        if profile_id not in rows:
            profile = profile_index(load_profiles(paths))[0].get(profile_id)
            if profile and not exclusion_reason(challenge, profile, load_ops(paths)):
                rows[profile_id] = new_progress_row(challenge, profile_id, now)
        row = rows.get(profile_id)
        if not row or row.get("excluded"):
            raise ValueError("Profil nimmt nicht aktiv teil.")
        if objective_id not in (row.get("progress") or {}):
            raise ValueError("Ziel nicht gefunden.")
        apply_amount(progress, challenge, row, objective_id, amount, now)
        progress["processed_events"].append(event_id)
        challenge_changed = note_provisional_winner(challenge, progress)
        save_progress(paths, progress)
        if challenge_changed:
            save_challenges(paths, challenges)
        append_event(paths, {"type": "progress", **event})
        if challenge.get("end_mode") == "first_completion" and first_completion_reached(challenge, progress):
            completed = finish_challenge(paths, challenge_id, now=now, reason="first_completion")
            return {"recorded": True, "profile_progress": row, "challenge_completed": completed}
        return {"recorded": True, "profile_progress": row}


# --------------------------------------------------------------------------- saving / editing

def _objective_has_progress(rows, objective_id):
    return any(int(((row.get("progress") or {}).get(objective_id) or {}).get("current") or 0) > 0 for row in rows.values())


def plan_active_objective_changes(previous, challenge, rows):
    """Rename map for objective ids, or ValueError when progress would be lost."""
    prev_objectives = previous.get("objectives") or []
    new_objectives = challenge.get("objectives") or []
    prev_ids = [item.get("id") for item in prev_objectives]
    new_ids = [item.get("id") for item in new_objectives]
    rename = {}
    for index, old in enumerate(prev_objectives):
        old_id = old.get("id")
        if old_id in new_ids:
            current = next(item for item in new_objectives if item.get("id") == old_id)
            if (current.get("metric"), current.get("material")) != (old.get("metric"), old.get("material")) and _objective_has_progress(rows, old_id):
                raise ValueError(
                    f"Ziel '{old_id}': Metrik oder Material kann bei laufender Challenge mit Fortschritt nicht geändert werden."
                )
            continue
        candidate = new_objectives[index] if index < len(new_objectives) else None
        if (
            candidate
            and candidate.get("id") not in prev_ids
            and candidate.get("id") not in rename.values()
            and (candidate.get("metric"), candidate.get("material")) == (old.get("metric"), old.get("material"))
        ):
            rename[old_id] = candidate.get("id")
            continue
        if _objective_has_progress(rows, old_id):
            raise ValueError(
                f"Ziel '{old_id}' hat bereits Fortschritt und kann bei laufender Challenge nicht entfernt werden. "
                "Ziel behalten oder die Challenge erst beenden."
            )
    return rename


def save_challenge(paths, raw, now=None):
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        existing = {item.get("challenge_id"): item for item in challenges.get("challenges") or []}
        raw_id = str((raw or {}).get("challenge_id") or (raw or {}).get("id") or "").strip()
        previous = existing.get(slugify(raw_id, "challenge")) if raw_id else None
        challenge = normalize_challenge(raw, previous=previous)
        previous = previous or existing.get(challenge["challenge_id"])
        if previous and previous.get("status") in {"completed", "cancelled"}:
            raise ValueError("Abgeschlossene Challenges duerfen nicht veraendert werden.")
        if previous:
            requested = challenge["status"]
            challenge["status"] = previous.get("status") or "planned"
            if requested in {"draft", "planned"} and challenge["status"] in {"draft", "planned"}:
                challenge["status"] = requested
            challenge["created_at"] = previous.get("created_at") or challenge["created_at"]
        for key in RUNTIME_KEYS:
            # Low-level save keeps state fields of the input for new records (restore/compat path);
            # challenge_api.create/create_from_template strip them before they get here.
            if key in (raw or {}) and has_runtime_value((raw or {}).get(key)) and not previous:
                challenge[key] = copy.deepcopy(raw.get(key))
            elif previous and has_runtime_value(previous.get(key)):
                challenge[key] = copy.deepcopy(previous.get(key))
        rename = {}
        if previous and previous.get("status") in {"active", "paused"}:
            progress = load_progress(paths)
            rows = progress["progress"].get(challenge["challenge_id"]) or {}
            rename = plan_active_objective_changes(previous, challenge, rows)
            if challenge.get("end_mode") == "duration" and challenge.get("started_at") and challenge.get("duration_seconds"):
                started = parse_utc(challenge["started_at"])
                if started:
                    challenge["end_at"] = iso(started + timedelta(seconds=int(challenge["duration_seconds"])))
        existing[challenge["challenge_id"]] = challenge
        challenges["challenges"] = sorted(existing.values(), key=lambda item: (item.get("status", ""), item.get("name", "")))
        save_challenges(paths, challenges)
        if challenge.get("status") in {"active", "paused"}:
            sync_active_progress_definitions(paths, challenge, rename, now)
        return compat_view(challenge)


def has_runtime_value(value):
    return value is not None and value != "" and value != []


def sync_active_progress_definitions(paths, challenge, rename=None, now=None):
    now = to_utc(now)
    rename = rename or {}
    challenge_id = str(challenge.get("challenge_id") or "")
    if not challenge_id:
        return {"synced": False, "reason": "missing challenge_id"}
    with state_lock(paths):
        progress = load_progress(paths)
        rows = (progress.get("progress") or {}).get(challenge_id) or {}
        objective_by_id = {objective["id"]: objective for objective in challenge.get("objectives") or []}
        if not rows or not objective_by_id:
            return {"synced": False, "reason": "no_active_progress"}
        for row in rows.values():
            current = row.setdefault("progress", {})
            for old_id, new_id in rename.items():
                if old_id in current and new_id not in current:
                    current[new_id] = current.pop(old_id)
            for objective_id, objective in objective_by_id.items():
                entry = current.setdefault(objective_id, {"current": 0, "target": 0, "completed": False, "reached_at": "", "reached_seq": 0})
                entry["target"] = int(objective.get("target") or entry.get("target") or 0)
                entry["completed"] = entry["target"] > 0 and int(entry.get("current") or 0) >= entry["target"]
            for objective_id in list(current.keys()):
                if objective_id not in objective_by_id:
                    removed = current.pop(objective_id)
                    if int(removed.get("current") or 0) > 0:
                        row.setdefault("legacy_progress", {})[objective_id] = removed
            refresh_row_status(progress, row, now)
        if rename:
            snapshots = progress.get("stat_snapshots") or {}
            for key in list(snapshots):
                parts = key.split("|")
                if len(parts) >= 4 and parts[0] == challenge_id and parts[2] in rename:
                    parts[2] = rename[parts[2]]
                    snapshots["|".join(parts)] = snapshots.pop(key)
        save_progress(paths, progress)
        append_event(paths, {"type": "challenge_progress_definition_synced", "challenge_id": challenge_id, "renamed": rename})
        return {"synced": True, "challenge_id": challenge_id, "renamed": rename}


def get_challenge(paths, challenge_id):
    return compat_view(_find(load_challenges(paths), challenge_id))


def get_challenge_raw(paths, challenge_id):
    return copy.deepcopy(_find(load_challenges(paths), challenge_id))


# --------------------------------------------------------------------------- lifecycle

def start_challenge(paths, challenge_id, profiles=None, worlds=None, now=None):
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        selected = _find(challenges, challenge_id)
        if not selected:
            raise ValueError("Challenge nicht gefunden.")
        if selected.get("status") in {"active", "paused"}:
            raise ValueError("Challenge läuft bereits.")
        if selected.get("status") in {"completed", "cancelled"}:
            raise ValueError("Abgeschlossene Challenges können nicht erneut gestartet werden; bitte duplizieren.")
        profile_list = profiles if profiles is not None else load_profiles(paths).get("profiles", [])
        validation = validate_challenge(selected, profile_list, worlds)
        if not validation["valid"]:
            raise ValueError("; ".join(validation["errors"]))
        selected["status"] = "active"
        selected["started_at"] = iso(now)
        for key in ("winner_profile_id", "winner_profile_ids", "winner_decided_at", "last_error", "paused_at"):
            selected.pop(key, None)
        if selected.get("end_mode") == "duration" and int(selected.get("duration_seconds") or 0) > 0:
            selected["end_at"] = iso(now + timedelta(seconds=int(selected["duration_seconds"])))
        progress = load_progress(paths)
        progress["progress"].setdefault(challenge_id, {})
        ensure_participants(progress, selected, profile_list, load_ops(paths), now)
        progress["login_notified"][challenge_id] = {}
        # The reward bundle is reserved now (round_robin advances here), so login messages and the end name the same one.
        reward_state = load_reward_state(paths)
        rewards.choose_bundle(reward_state, selected)
        save_reward_state(paths, reward_state)
        save_challenges(paths, challenges)
        save_progress(paths, progress)
        append_event(paths, {"type": "challenge_started", "challenge_id": challenge_id})
        return compat_view(selected)


def pause_challenge(paths, challenge_id, now=None):
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        selected = _find(challenges, challenge_id)
        if not selected:
            raise ValueError("Challenge nicht gefunden.")
        if selected.get("status") != "active":
            raise ValueError("Nur laufende Challenges können pausiert werden.")
        selected["status"] = "paused"
        selected["paused_at"] = iso(now)
        save_challenges(paths, challenges)
        append_event(paths, {"type": "challenge_paused", "challenge_id": challenge_id})
        return copy.deepcopy(selected)


def resume_challenge(paths, challenge_id, now=None):
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        selected = _find(challenges, challenge_id)
        if not selected:
            raise ValueError("Challenge nicht gefunden.")
        if selected.get("status") != "paused":
            raise ValueError("Nur pausierte Challenges können fortgesetzt werden.")
        selected["status"] = "active"
        selected["resumed_at"] = iso(now)
        selected.pop("paused_at", None)
        progress = load_progress(paths)
        # Re-baseline: whatever was played during the pause does not count.
        prefix = f"{challenge_id}|"
        progress["stat_snapshots"] = {key: value for key, value in progress["stat_snapshots"].items() if not key.startswith(prefix)}
        save_progress(paths, progress)
        save_challenges(paths, challenges)
        append_event(paths, {"type": "challenge_resumed", "challenge_id": challenge_id})
        return copy.deepcopy(selected)


def ranking_value(profile_payload, objective_id):
    objective = (profile_payload.get("progress") or {}).get(objective_id) or {}
    return int(objective.get("current") or 0)


def _completion_key(row):
    return (row.get("completed_at") or "9999", int(row.get("completed_seq") or 0), row.get("profile_id") or "")


def decide_winners(challenge, progress_payload):
    """Winners with tie-break 'earlier at the goal' (completion time/sequence per profile)."""
    rows = [
        row
        for row in (((progress_payload.get("progress") or {}).get(challenge.get("challenge_id")) or {}).values())
        if not row.get("excluded") and row.get("profile_id")
    ]
    mode = challenge.get("winner_mode")
    if mode == "first_completion":
        completed = sorted((row for row in rows if profile_progress_complete(row)), key=_completion_key)
        return [completed[0]["profile_id"]] if completed else []
    if mode == "highest_value_at_end":
        objective_id = challenge.get("ranking_objective_id")
        if not rows or not objective_id:
            return []
        best = max(ranking_value(row, objective_id) for row in rows)
        if best <= 0:
            return []
        tied = [row for row in rows if ranking_value(row, objective_id) == best]

        def reached(row):
            entry = (row.get("progress") or {}).get(objective_id) or {}
            return (entry.get("reached_at") or "9999", int(entry.get("reached_seq") or 0), row.get("profile_id") or "")

        return [sorted(tied, key=reached)[0]["profile_id"]]
    if mode == "individual_completion":
        return [row["profile_id"] for row in sorted((row for row in rows if profile_progress_complete(row)), key=_completion_key)]
    return []


def finish_challenge(paths, challenge_id, now=None, reason="manual", manual_winners=None, with_winners=True):
    """The single completion path: winners, titles, reward journal, history."""
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        selected = _find(challenges, challenge_id)
        if not selected:
            raise ValueError("Challenge nicht gefunden.")
        if selected.get("status") in {"completed", "cancelled"}:
            for snapshot in reversed(load_history(paths).get("completed") or []):
                if snapshot.get("challenge_id") == challenge_id:
                    return snapshot
            return copy.deepcopy(selected)
        progress = load_progress(paths)
        if with_winners:
            winners = [str(item).strip() for item in (manual_winners or []) if str(item).strip()] or decide_winners(selected, progress)
        else:
            winners = []
        selected["status"] = "completed" if with_winners else "cancelled"
        selected["completed_at" if with_winners else "cancelled_at"] = iso(now)
        selected["end_reason"] = reason
        selected["winner_profile_ids"] = winners
        if len(winners) == 1:
            selected["winner_profile_id"] = winners[0]
        else:
            selected.pop("winner_profile_id", None)
        if winners:
            selected.setdefault("winner_decided_at", iso(now))
            state = load_reward_state(paths)
            index = rewards.choose_bundle(state, selected)
            selected["reward_bundle_index"] = index
            title = title_for_challenge(selected)
            if title:
                title_result = rotate_titles(paths, selected, winners, title)
                if title_result.get("rotated"):
                    selected["title_awarded"] = title_result
            by_id = profile_index(load_profiles(paths))[0]
            winner_info = [
                {"profile_id": pid, "display_name": (by_id.get(pid) or {}).get("display_name") or pid}
                for pid in winners
            ]
            rewards.queue_grants(state, selected, winner_info, now)
            save_reward_state(paths, state)
        else:
            state = load_reward_state(paths)
            if rewards.release_bundle(state, challenge_id):
                save_reward_state(paths, state)
        history = load_history(paths)
        snapshot = copy.deepcopy(selected)
        snapshot["final_progress"] = copy.deepcopy((progress.get("progress") or {}).get(challenge_id, {}))
        snapshot["archived_at"] = iso(now)
        snapshot["archive_reason"] = reason
        history.setdefault("completed", []).append(snapshot)
        save_history(paths, history)
        save_challenges(paths, challenges)
        append_event(paths, {"type": "challenge_completed" if with_winners else "challenge_cancelled", "challenge_id": challenge_id, "winner_profile_ids": winners, "reason": reason})
        return snapshot


def complete_challenge(paths, challenge_id, manual_winners=None, now=None):
    """Compat wrapper (pre-v2 UI): end with winner evaluation."""
    return finish_challenge(paths, challenge_id, now=now, reason="manual", manual_winners=manual_winners)


def cancel_challenge(paths, challenge_id, now=None):
    return finish_challenge(paths, challenge_id, now=now, reason="cancelled", with_winners=False)


# --------------------------------------------------------------------------- stats

def stats_dirs(data_dir, active_world=""):
    root = Path(data_dir)
    candidates = []
    if active_world:
        world = str(active_world).strip()
        candidates.extend([root / world / "stats", root / world / "players" / "stats"])
    candidates.extend([root / "stats", root / "players" / "stats"])
    seen = set()
    result = []
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_dir():
            result.append(candidate)
    return result


def stat_snapshot_key(data_dir, stat_file):
    try:
        return Path(stat_file).relative_to(Path(data_dir)).as_posix().lower()
    except ValueError:
        return Path(stat_file).name.lower()


def stat_file_world(data_dir, stat_file):
    try:
        parts = Path(stat_file).relative_to(Path(data_dir)).parts
    except ValueError:
        return ""
    if len(parts) >= 3 and parts[0].lower() not in {"stats", "players"}:
        return parts[0]
    return ""


def load_stat_file(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    stats = data.get("stats") if isinstance(data, dict) else {}
    return stats if isinstance(stats, dict) else {}


def normalize_stat_target(value):
    text = str(value or "").strip()
    if not text:
        return ""
    return text if ":" in text else f"minecraft:{text}"


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def stat_value_for_objective(stats, objective):
    metric = METRICS_BY_ID.get(objective.get("metric"))
    if metric is None:
        legacy_type = objective.get("type")
        metric = METRICS_BY_ID.get(LEGACY_TYPE_TO_METRIC.get(legacy_type, ""))
        if metric is None:
            return 0
    if metric["source"] != "stats":
        return 0
    category = stats.get(metric["stat_category"]) or {}
    if metric["requires_material"]:
        material = normalize_stat_target(objective.get("material") or objective.get("stat") or objective.get("mob"))
        if metric["id"] == "blocks_mined" and not category:
            category = stats.get("minecraft:mine_block") or {}
        return _int(category.get(material)) if isinstance(category, dict) else 0
    if not isinstance(category, dict):
        return 0
    return sum(_int(category.get(key)) for key in metric["stat_keys"])


def profile_for_stat_file(profile_data, stat_file):
    uuid_value = Path(stat_file).stem.lower()
    compact = uuid_value.replace("-", "")
    for profile in profile_data.get("profiles") or []:
        for account in profile.get("accounts") or []:
            value = str(account.get("uuid") or "").lower()
            if value and value in {uuid_value, compact}:
                return profile
    return None


def counted_objectives(challenge):
    result = []
    for objective in challenge.get("objectives") or []:
        metric = METRICS_BY_ID.get(objective.get("metric"))
        if metric and metric["source"] == "stats" and objective.get("id"):
            result.append(objective)
    return result


def _collect_into(progress, challenges, profile_data, data_dir, active_world, now):
    """Count stat deltas for every active challenge in memory. Returns (recorded, scanned)."""
    active = [item for item in challenges if item.get("status") == "active" and counted_objectives(item)]
    snapshots = progress.setdefault("stat_snapshots", {})
    recorded = 0
    scanned = 0
    if not active:
        return 0, 0
    for stats_dir in stats_dirs(data_dir, active_world):
        for stat_file in sorted(stats_dir.glob("*.json"), key=lambda item: item.name.lower()):
            scanned += 1
            profile = profile_for_stat_file(profile_data, stat_file)
            if not profile:
                continue
            profile_id = str(profile.get("profile_id") or "")
            stats = None
            file_key = stat_snapshot_key(data_dir, stat_file)
            world = stat_file_world(data_dir, stat_file).lower()
            for challenge in active:
                row = (progress["progress"].get(challenge["challenge_id"]) or {}).get(profile_id)
                if row is None:
                    continue
                if stats is None:
                    stats = load_stat_file(stat_file)
                if not stats:
                    break
                for objective in counted_objectives(challenge):
                    scope = str(objective.get("world_scope") or "all")
                    if scope != "all" and scope.lower() != world:
                        continue
                    value = stat_value_for_objective(stats, objective)
                    key = f"{challenge['challenge_id']}|{profile_id}|{objective['id']}|{file_key}"
                    previous = snapshots.get(key)
                    snapshots[key] = value
                    if previous is None:
                        continue  # baseline: statistics from before joining never count
                    delta = value - _int(previous)
                    if delta <= 0 or row.get("excluded"):
                        continue
                    if apply_amount(progress, challenge, row, objective["id"], delta, now):
                        recorded += 1
    if recorded:  # only on real progress, so an idle tick does not rewrite the file
        progress["last_stats_scan"] = iso(now)
        progress["last_stats_files_scanned"] = scanned
        progress["last_stats_progress_events"] = recorded
    return recorded, scanned


def collect_stats_progress(paths, data_dir, active_world="", max_events=500, now=None):
    """Compat entry point: count stats for all active challenges, end first_completion ones."""
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        active = [item for item in challenges["challenges"] if item.get("status") == "active"]
        if not active:
            return {"recorded": 0, "scanned_files": 0, "reason": "no_active_challenge"}
        if not any(counted_objectives(item) for item in active):
            return {"recorded": 0, "scanned_files": 0, "reason": "no_supported_objectives"}
        progress = load_progress(paths)
        profile_data = load_profiles(paths)
        ops = load_ops(paths)
        for challenge in active:
            ensure_participants(progress, challenge, profile_data.get("profiles") or [], ops, now)
        recorded, scanned = _collect_into(progress, challenges["challenges"], profile_data, data_dir, active_world, now)
        changed = any(note_provisional_winner(challenge, progress) for challenge in active)
        save_progress(paths, progress)
        if changed:
            save_challenges(paths, challenges)
        result = {"recorded": recorded, "scanned_files": scanned}
        for challenge in active:
            if challenge.get("end_mode") == "first_completion" and first_completion_reached(challenge, progress):
                finish_challenge(paths, challenge["challenge_id"], now=now, reason="first_completion")
                result.setdefault("completed_ids", []).append(challenge["challenge_id"])
        if result.get("completed_ids"):
            result.update({"completed": True, **completion_summary(paths, result["completed_ids"][0])})
        return result


# --------------------------------------------------------------------------- titles

def title_for_challenge(challenge):
    pool = challenge.get("reward_pool") or {}
    bundles = pool.get("bundles") or []
    index = challenge.get("reward_bundle_index")
    bundle = bundles[index] if isinstance(index, int) and 0 <= index < len(bundles) else (bundles[0] if bundles else [])
    for reward in bundle:
        if reward.get("type") == "title" and reward.get("title"):
            return str(reward.get("title")).strip()
    return ""


def safe_scoreboard_team(value):
    return rewards.safe_scoreboard_team(value)


def minecraft_json_text(text, color="gold"):
    return json.dumps({"text": str(text or ""), "color": color}, ensure_ascii=False, separators=(",", ":"))


def command_quoted(text):
    return rewards.command_quoted(text)


LEGACY_TARGET_RE = re.compile(r"^\.?[A-Za-z0-9_-]{1,36}$")


def visible_title_commands_for_profile(profile, title):
    title = legacy_title_text(title)
    if not title:
        return []
    commands = []
    for account in profile.get("accounts") or []:
        target = str(account.get("uuid") or account.get("server_name") or account.get("name") or "").strip()
        player_name = str(account.get("server_name") or account.get("name") or account.get("display_name") or "").strip()
        target = target if LEGACY_TARGET_RE.fullmatch(target) else ""
        player_name = player_name if LEGACY_TARGET_RE.fullmatch(player_name) else ""
        commands.extend(rewards.title_display_commands(player_name, target, title))
    return commands


def visible_title_commands(paths, profile_id, title):
    profile_data = load_profiles(paths)
    by_id, _by_account = profile_index(profile_data)
    profile = by_id.get(str(profile_id or "")) or {}
    return visible_title_commands_for_profile(profile, title)


def rotate_titles(paths, challenge, winner_profile_ids, title=None):
    winners = [str(item) for item in winner_profile_ids or [] if str(item)]
    if not winners:
        return {"rotated": False, "reason": "no_winner"}
    title = title or title_for_challenge(challenge)
    if not title:
        return {"rotated": False, "reason": "empty_title"}
    with state_lock(paths):
        titles = load_titles(paths)
        previous_holders = titles["holders"].get(title) or ([titles["titles"].get(title)] if titles["titles"].get(title) else [])
        titles["titles"][title] = winners[0]
        titles["holders"][title] = winners
        titles["rotations"].append(
            {
                "timestamp": now_iso(),
                "challenge_id": challenge.get("challenge_id"),
                "title": title,
                "previous_profile_id": previous_holders[0] if previous_holders else None,
                "previous_profile_ids": previous_holders,
                "new_profile_id": winners[0],
                "new_profile_ids": winners,
            }
        )
        save_titles(paths, titles)
        profile_data = load_profiles(paths)
        by_id, _by_account = profile_index(profile_data)
        for previous in previous_holders:
            if previous and previous not in winners and previous in by_id and by_id[previous].get("current_title") == title:
                by_id[previous]["current_title"] = ""
        for profile_id in winners:
            if profile_id in by_id:
                by_id[profile_id]["current_title"] = title
        save_profiles(paths, profile_data)
        append_event(paths, {"type": "title_rotated", "challenge_id": challenge.get("challenge_id"), "title": title, "winner_profile_ids": winners})
        return {"rotated": True, "title": title, "winner_profile_id": winners[0], "winner_profile_ids": winners}


def ensure_completed_titles(paths, challenges):
    """Repair titles that are missing entirely (never re-assign a title someone else won later)."""
    titles = load_titles(paths)
    repaired = 0
    for challenge in challenges.get("challenges") or []:
        if challenge.get("status") != "completed":
            continue
        winners = challenge.get("winner_profile_ids") or ([challenge.get("winner_profile_id")] if challenge.get("winner_profile_id") else [])
        winners = [winner for winner in winners if winner]
        title = title_for_challenge(challenge)
        if not winners or not title or title in (titles.get("titles") or {}):
            continue
        if rotate_titles(paths, challenge, winners, title).get("rotated"):
            titles = load_titles(paths)
            repaired += 1
    return {"repaired": repaired}


def completion_summary(paths, challenge_id):
    challenge = _find(load_challenges(paths), challenge_id)
    if not challenge or challenge.get("status") != "completed":
        return {"completed": False, "reason": "not_completed"}
    winners = challenge.get("winner_profile_ids") or ([challenge.get("winner_profile_id")] if challenge.get("winner_profile_id") else [])
    winners = [winner for winner in winners if winner]
    by_id, _by_account = profile_index(load_profiles(paths))
    names = [str((by_id.get(pid) or {}).get("display_name") or pid) for pid in winners]
    return {
        "completed": True,
        "challenge_id": challenge.get("challenge_id"),
        "name": challenge.get("name") or challenge.get("challenge_id"),
        "winner_profile_ids": winners,
        "winner_profile_id": winners[0] if len(winners) == 1 else "",
        "winner_name": names[0] if len(names) == 1 else "",
        "winner_names": names,
        "title": title_for_challenge(challenge) if winners else "",
    }


def completion_luckperms_commands(paths, challenge_id):
    """Compat: pre-v2 fixed effects as commands. The scheduler uses the reward journal instead."""
    summary = completion_summary(paths, challenge_id)
    winner = summary.get("winner_profile_id")
    if not winner:
        return []
    profile_data = load_profiles(paths)
    by_id, _by_account = profile_index(profile_data)
    profile = by_id.get(winner) or {}
    title = legacy_title_text(summary.get("title") or "")
    commands = ["lp creategroup challenge_winner", "lp creategroup challenge_fly", "lp group challenge_fly permission set essentials.fly true"]
    for other in profile_data.get("profiles") or []:
        if other.get("profile_id") == winner:
            continue
        for account in other.get("accounts") or []:
            target = str(account.get("uuid") or account.get("server_name") or account.get("name") or "").strip()
            if target and LEGACY_TARGET_RE.fullmatch(target):
                commands.append(f"lp user {target} parent remove challenge_winner")
    for account in profile.get("accounts") or []:
        target = str(account.get("uuid") or account.get("server_name") or account.get("name") or "").strip()
        if not target or not LEGACY_TARGET_RE.fullmatch(target):
            continue
        commands.append(f"lp user {target} parent add challenge_winner")
        commands.append(f"lp user {target} parent addtemp challenge_fly 7d")
    if title:
        commands.extend(visible_title_commands_for_profile(profile, title))
    return commands


# --------------------------------------------------------------------------- duplicate / deactivate / delete

def strip_runtime(challenge):
    payload = copy.deepcopy(challenge)
    payload.pop("_view", None)
    payload.pop("rewards", None)
    for key in RUNTIME_KEYS + ("final_progress", "archived_at", "archive_reason"):
        payload.pop(key, None)
    for objective in payload.get("objectives") or []:
        objective.pop("type", None)
    return payload


def unique_challenge_id(existing_ids, base):
    base = slugify(base, "challenge")[:56]
    candidate = base
    counter = 2
    while candidate in existing_ids:
        candidate = f"{base}_{counter}"
        counter += 1
    return candidate


def duplicate_challenge(paths, challenge_id):
    with state_lock(paths):
        challenge = _find(load_challenges(paths), challenge_id)
        if not challenge:
            raise ValueError("Challenge nicht gefunden.")
        existing = {item.get("challenge_id") for item in load_challenges(paths)["challenges"]}
        payload = strip_runtime(challenge)
        payload["challenge_id"] = unique_challenge_id(existing, f"{slugify(payload.get('name'), 'challenge')}_{uuid.uuid4().hex[:6]}")
        payload["name"] = rewards.safe_display(f"{payload.get('name')} Kopie", 60)
        payload["status"] = "planned"
        payload["created_at"] = now_iso()
        return save_challenge(paths, payload)


def _archive(paths, challenge, progress_rows, reason, now):
    history = load_history(paths)
    snapshot = copy.deepcopy(challenge)
    snapshot["final_progress"] = copy.deepcopy(progress_rows or {})
    snapshot["archived_at"] = iso(now)
    snapshot["archive_reason"] = reason
    history.setdefault("completed", []).append(snapshot)
    save_history(paths, history)


def deactivate_challenge(paths, challenge_id, now=None):
    """Compat (pre-v2 'Deaktivieren'): back to planned; progress is archived in history, not lost."""
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        selected = _find(challenges, challenge_id)
        if not selected:
            raise ValueError("Challenge nicht gefunden.")
        if selected.get("status") not in {"active", "paused"}:
            raise ValueError("Nur aktive Challenges koennen deaktiviert werden.")
        progress = load_progress(paths)
        rows = (progress.get("progress") or {}).pop(challenge_id, None)
        if rows:
            _archive(paths, selected, rows, "deactivated", now)
        prefix = f"{challenge_id}|"
        progress["stat_snapshots"] = {key: value for key, value in progress["stat_snapshots"].items() if not key.startswith(prefix)}
        progress["login_notified"].pop(challenge_id, None)
        reward_state = load_reward_state(paths)
        if rewards.release_bundle(reward_state, challenge_id):
            save_reward_state(paths, reward_state)
        selected["status"] = "planned"
        selected["deactivated_at"] = iso(now)
        for key in ("started_at", "paused_at", "winner_profile_id", "winner_decided_at"):
            selected.pop(key, None)
        save_progress(paths, progress)
        save_challenges(paths, challenges)
        append_event(paths, {"type": "challenge_deactivated", "challenge_id": challenge_id})
        return compat_view(selected)


def delete_challenge(paths, challenge_id, allow_active=False, now=None):
    """Delete drafts, planned and finished challenges; history stays. Active only with allow_active (compat)."""
    now = to_utc(now)
    with state_lock(paths):
        challenges = load_challenges(paths)
        deleted = _find(challenges, challenge_id)
        if not deleted:
            raise ValueError("Challenge nicht gefunden.")
        if deleted.get("status") in {"active", "paused"} and not allow_active:
            raise ValueError("Laufende Challenges koennen nicht geloescht werden; erst beenden oder abbrechen.")
        challenges["challenges"] = [item for item in challenges["challenges"] if item.get("challenge_id") != challenge_id]
        if deleted.get("status") in {"active", "paused"}:
            progress = load_progress(paths)
            rows = (progress.get("progress") or {}).pop(challenge_id, None)
            _archive(paths, deleted, rows, "deleted_while_running", now)
            progress["login_notified"].pop(challenge_id, None)
            save_progress(paths, progress)
            reward_state = load_reward_state(paths)
            if rewards.release_bundle(reward_state, challenge_id):
                save_reward_state(paths, reward_state)
        save_challenges(paths, challenges)
        append_event(paths, {"type": "challenge_deleted", "challenge_id": challenge_id})
        return compat_view(deleted)


# --------------------------------------------------------------------------- human texts

def reward_text(challenge, reward_state=None):
    """Reward as shown to players. A started challenge has its bundle reserved: exact text.

    Before the start (round_robin) the bundle is not known yet, so all bundles are listed honestly.
    """
    pool = challenge.get("reward_pool") or {}
    bundles = pool.get("bundles") or []
    if not bundles:
        return "keine"
    index = challenge.get("reward_bundle_index")
    if not isinstance(index, int) or isinstance(index, bool) or index >= len(bundles):
        index = rewards.reserved_index(reward_state, challenge)
    if index is None:
        if pool.get("selection") == "round_robin" and len(bundles) > 1:
            return "reihum: " + " / ".join(rewards.describe_bundle(bundle) for bundle in bundles)
        index = 0
    return rewards.describe_bundle(bundles[index])


def end_text(challenge, tz_name=None):
    mode = challenge.get("end_mode")
    if mode in {"scheduled", "duration"} and challenge.get("end_at"):
        return format_local(challenge.get("end_at"), tz_name)
    if mode == "duration":
        return f"nach {format_duration(int(challenge.get('duration_seconds') or 0))}"
    if mode == "first_completion":
        return "beim ersten Abschluss"
    return "offen (manuelles Ende)"


def login_message_components(challenge, tz_name=None, reward_state=None):
    goals = "; ".join(objective_text(objective) for objective in challenge.get("objectives") or [])
    parts = [
        {"text": "[Challenge] ", "color": "gold"},
        {"text": rewards.safe_display(challenge.get("name"), 60), "color": "yellow"},
        {"text": f" – Ziel: {rewards.safe_display(goals, 160)}", "color": "white"},
        {"text": f" · Belohnung: {rewards.safe_display(reward_text(challenge, reward_state), 120)}", "color": "aqua"},
        {"text": f" · Ende: {end_text(challenge, tz_name)}", "color": "gray"},
    ]
    if challenge.get("login_text"):
        parts.append({"text": f" · {rewards.safe_display(challenge.get('login_text'), 160)}", "color": "white"})
    return parts


def login_message_command(challenge, player, tz_name=None, reward_state=None):
    target = rewards.game_target(player.get("name"), player.get("uuid"))
    return f"tellraw {target} {rewards.json_text(login_message_components(challenge, tz_name, reward_state))}"


def row_fraction(challenge, row):
    values = []
    for objective in challenge.get("objectives") or []:
        entry = (row.get("progress") or {}).get(objective["id"]) or {}
        target = int(entry.get("target") or objective.get("target") or 0)
        values.append(min(1.0, int(entry.get("current") or 0) / target) if target else 0.0)
    return sum(values) / len(values) if values else 0.0


def ranking(challenge, progress, profile_names, limit=10):
    rows = [row for row in ((progress.get("progress") or {}).get(challenge.get("challenge_id")) or {}).values() if not row.get("excluded")]
    if challenge.get("winner_mode") == "highest_value_at_end":
        objective_id = challenge.get("ranking_objective_id")

        def key(row):
            entry = (row.get("progress") or {}).get(objective_id) or {}
            return (-int(entry.get("current") or 0), entry.get("reached_at") or "9999", int(entry.get("reached_seq") or 0))
    else:
        def key(row):
            done = profile_progress_complete(row)
            return (0 if done else 1, _completion_key(row) if done else ("", 0, ""), -row_fraction(challenge, row))
    result = []
    for position, row in enumerate(sorted(rows, key=key)[:limit], start=1):
        objectives = []
        for objective in challenge.get("objectives") or []:
            entry = (row.get("progress") or {}).get(objective["id"]) or {}
            unit = objective.get("target_unit") or "Stück"
            objectives.append(
                {
                    "id": objective["id"],
                    "current_value": from_internal(entry.get("current"), unit, 1 if UNITS.get(unit, {}).get("factor", 1) > 1 else 0),
                    "target_value": objective.get("target_value"),
                    "unit": unit,
                    "text": f"{quantity_text(entry.get('current'), unit).rsplit(' ', 1)[0]} / {objective_target_text(objective)}",
                    "completed": bool(entry.get("completed")),
                }
            )
        result.append(
            {
                "position": position,
                "profile_id": row.get("profile_id"),
                "display_name": profile_names.get(row.get("profile_id"), row.get("profile_id")),
                "completed": profile_progress_complete(row),
                "completed_at": row.get("completed_at") or "",
                "percent": round(row_fraction(challenge, row) * 100),
                "objectives": objectives,
            }
        )
    return result


def status_summary(paths, now=None, tz_name=None, ranking_limit=10):
    now = to_utc(now)
    challenges = load_challenges(paths)["challenges"]
    progress = load_progress(paths)
    profile_names = {profile.get("profile_id"): profile.get("display_name") for profile in load_profiles(paths).get("profiles") or []}
    reward_state = load_reward_state(paths)
    groups = {"active": [], "scheduled": [], "planned": [], "completed": []}
    for challenge in challenges:
        challenge = copy.deepcopy(challenge)
        challenge["objectives"] = [display_objective(item) for item in challenge.get("objectives", [])]
        status = challenge.get("status")
        end_at = parse_utc(challenge.get("end_at")) if challenge.get("end_at") else None
        start_at = parse_utc(challenge.get("start_at")) if challenge.get("start_at") else None
        remaining = int((end_at - now).total_seconds()) if end_at and status in {"active", "paused"} else None
        entry = {
            "challenge_id": challenge.get("challenge_id"),
            "name": challenge.get("name"),
            "status": status,
            "category": challenge.get("category"),
            "difficulty": challenge.get("difficulty"),
            "template_id": challenge.get("template_id"),
            "start_mode": challenge.get("start_mode"),
            "end_mode": challenge.get("end_mode"),
            "start_at": challenge.get("start_at") or challenge.get("started_at") or "",
            "end_at": challenge.get("end_at") or "",
            "start_local": format_local(start_at or challenge.get("started_at"), tz_name) if (start_at or challenge.get("started_at")) else "",
            "end_text": end_text(challenge, tz_name),
            "remaining_seconds": max(0, remaining) if remaining is not None else None,
            "remaining_text": format_duration(remaining) if remaining is not None else "",
            "objectives": [
                {
                    "id": objective.get("id"),
                    "name": objective.get("name"),
                    "metric": objective.get("metric"),
                    "material": objective.get("material"),
                    "target_value": objective.get("target_value"),
                    "target_unit": objective.get("target_unit"),
                    "text": objective_text(objective),
                }
                for objective in challenge.get("objectives") or []
            ],
            "winner_mode": challenge.get("winner_mode"),
            "reward_text": reward_text(challenge, reward_state),
            "exclude_ops": bool(challenge.get("exclude_ops")),
            "participants": len([row for row in ((progress["progress"].get(challenge.get("challenge_id")) or {}).values()) if not row.get("excluded")]),
            "ranking": ranking(challenge, progress, profile_names, ranking_limit) if status in {"active", "paused"} else [],
            "winners": [profile_names.get(pid, pid) for pid in challenge.get("winner_profile_ids") or []],
            "validation": validate_challenge(challenge),
        }
        if status in {"active", "paused"}:
            groups["active"].append(entry)
        elif status == "planned" and challenge.get("start_mode") in {"scheduled", "immediate"}:
            groups["scheduled"].append(entry)
        elif status in {"planned", "draft"}:
            groups["planned"].append(entry)
        else:
            entry["final_ranking"] = []
            groups["completed"].append(entry)
    groups["active"].sort(key=lambda item: (item.get("end_at") or "9999", item.get("name") or ""))
    groups["scheduled"].sort(key=lambda item: (item.get("start_at") or "9999", item.get("name") or ""))
    groups["completed"].sort(key=lambda item: item.get("end_at") or "", reverse=True)
    groups["now"] = iso(now)
    groups["timezone"] = str(tz_name or configured_tz_name())
    return groups


# --------------------------------------------------------------------------- online players / rcon

LIST_NAME_RE = re.compile(r"^\.?[A-Za-z0-9_]{1,16}$")
RCON_FAILURE_PATTERNS = (
    "no player was found",
    "no entity was found",
    "unknown or incomplete command",
    "incorrect argument",
    "could not be found",
    "an unexpected error",
)


def parse_list_output(output):
    text = str(output or "")
    if ":" not in text:
        return []
    names = []
    for part in text.split(":", 1)[1].split(","):
        name = re.sub(r"§.", "", part).strip()
        if LIST_NAME_RE.fullmatch(name):
            names.append(name)
    return names


def rcon_executor_from_env(environ=None):
    environ = environ if environ is not None else os.environ
    if str(environ.get("ENABLE_RCON") or "").upper() != "TRUE" or not environ.get("RCON_PASSWORD"):
        return None
    port = str(environ.get("RCON_PORT") or "25575")
    if not port.isdigit():
        return None
    password = str(environ.get("RCON_PASSWORD"))

    def run(command):
        if command == "list":  # shared snapshot: one `list` for all pollers within a few seconds
            shared = rcon_client.read_snapshot("list")
            if shared is not None:
                return True, shared.strip()
        try:
            result = subprocess.run(
                ["rcon-cli", "--host", "127.0.0.1", "--port", port, "--password", password, command],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except subprocess.TimeoutExpired as exc:
            raise rewards.RconAmbiguous("rcon-cli: Zeitüberschreitung") from exc
        except OSError as exc:  # rcon-cli missing or not executable: nothing was sent
            raise rewards.RconUnavailable(f"rcon-cli nicht ausführbar: {exc.__class__.__name__}") from exc
        output = (result.stdout or result.stderr or "").strip()
        if result.returncode != 0:
            kind = rewards.classify_rcon_error(output)
            if kind == "transport":
                raise rewards.RconUnavailable(rewards.safe_display(output, 120) or "RCON nicht erreichbar")
            if kind == "ambiguous":
                raise rewards.RconAmbiguous(rewards.safe_display(output, 120) or "Ausgang unklar")
        failed = result.returncode != 0 or any(pattern in output.lower() for pattern in RCON_FAILURE_PATTERNS)
        if command == "list" and not failed:
            rcon_client.store_snapshot(output, "list")
        return (not failed), output

    return run


def usercache_uuids(paths):
    data = read_json(paths.get("usercache") or Path(paths["root"]).parent / "usercache.json", [])
    result = {}
    for entry in data:
        if isinstance(entry, dict) and entry.get("name") and entry.get("uuid"):
            result[str(entry["name"]).lower()] = str(entry["uuid"]).lower()
    return result


def make_player_resolver(profile_data, online_names):
    online = {str(name).lower() for name in online_names or []}
    by_id = profile_index(profile_data)[0]

    def resolve(profile_id):
        profile = by_id.get(str(profile_id or ""))
        if not profile:
            return None
        fallback = None
        for account in profile.get("accounts") or []:
            names = [str(account.get(key) or "").strip() for key in ("server_name", "name")]
            names = [name for name in names if name]
            candidate = {"name": names[0] if names else "", "uuid": account_uuid(account), "online": False}
            for name in names:
                if name.lower() in online:
                    return {"name": name, "uuid": account_uuid(account), "online": True}
            if fallback is None:
                fallback = candidate
        return fallback

    return resolve


# --------------------------------------------------------------------------- reward journal access

def list_grants(paths, status=None):
    """Journal entries (optionally one status), newest first, for an admin view."""
    state = load_reward_state(paths)
    grants = [copy.deepcopy(grant) for grant in state["grants"].values() if not status or grant.get("status") == status]
    return sorted(grants, key=lambda item: (item.get("created_at") or "", item.get("grant_id") or ""), reverse=True)


def retry_grant(paths, grant_id, confirm_review=False):
    """Queue a failed (or, if confirmed, needs_review) grant again; attempts start from zero.

    needs_review means the outcome is unknown (crash/timeout while delivering): a retry may deliver
    twice, so it needs confirm_review=True after the admin checked the player's inventory.
    """
    with state_lock(paths):
        state = load_reward_state(paths)
        grant = state["grants"].get(str(grant_id or ""))
        if not grant:
            raise ValueError("Vergabe nicht gefunden.")
        status = grant.get("status")
        if status == "needs_review" and not confirm_review:
            raise ValueError("Ausgang dieser Vergabe ist unklar; erneutes Senden kann doppelt vergeben. Erst prüfen, dann mit Bestätigung erneut einreihen.")
        if status not in {"failed", "needs_review"}:
            raise ValueError("Nur fehlgeschlagene Vergaben können erneut eingereiht werden.")
        previous_error = grant.get("last_error") or ""
        grant["status"] = "pending"
        grant["attempts"] = 0
        grant["last_error"] = ""
        grant["retried_at"] = now_iso()
        grant["retry_count"] = int(grant.get("retry_count") or 0) + 1
        if previous_error:
            grant["previous_error"] = previous_error[:300]
        save_reward_state(paths, state)
        append_event(paths, {"type": "reward_grant_requeued", "grant_id": grant["grant_id"]})
        return copy.deepcopy(grant)


# --------------------------------------------------------------------------- scheduler

def _fingerprint(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def _start_due(challenge, now):
    if challenge.get("status") != "planned":
        return False
    if challenge.get("start_mode") == "immediate":
        return True
    if challenge.get("start_mode") == "scheduled":
        start_at = parse_utc(challenge.get("start_at"))
        return bool(start_at and start_at <= now)
    return False


def _end_due(challenge, progress, now):
    if challenge.get("status") not in {"active", "paused"}:
        return ""
    mode = challenge.get("end_mode")
    if mode in {"scheduled", "duration"}:
        end_at = parse_utc(challenge.get("end_at"))
        if end_at is None and mode == "duration" and challenge.get("started_at"):
            started = parse_utc(challenge.get("started_at"))
            if started:
                end_at = started + timedelta(seconds=int(challenge.get("duration_seconds") or 0))
        if end_at and end_at <= now:
            return mode
    if mode == "first_completion" and challenge.get("status") == "active" and first_completion_reached(challenge, progress):
        return "first_completion"
    return ""


ROTATION_INTERVAL = timedelta(days=7)


def configure_rotation(paths, payloads, start_at, now=None):
    """Persist the validated package snapshot; repeated activation is idempotent."""
    with state_lock(paths):
        data = load_challenges(paths)
        current = data.get("weekly_rotation") or {}
        if current.get("enabled"):
            return current
        rotation = {
            "enabled": True, "next_at": iso(start_at),
            "cursor": int(current.get("cursor", 0)),
            "payloads": copy.deepcopy(payloads),
        }
        data["weekly_rotation"] = rotation
        save_challenges(paths, data)
        return copy.deepcopy(rotation)


def stop_rotation(paths):
    with state_lock(paths):
        data = load_challenges(paths)
        rotation = data.get("weekly_rotation") or {}
        rotation["enabled"] = False
        # A queued run may survive a crash before start. Stopping cancels it too.
        for challenge in data["challenges"]:
            if challenge.get("challenge_id") == rotation.get("current_id") and challenge.get("status") == "planned":
                challenge["status"] = "cancelled"
        data["weekly_rotation"] = rotation
        save_challenges(paths, data)


def queue_rotation_due(paths, now):
    """One catch-up only. Cursor, due date and queued challenge share one atomic write.

    The regular start phase recovers a crash after this write. A queued run is
    never replaced by another catch-up, even after an extended interruption.
    """
    with state_lock(paths):
        data = load_challenges(paths)
        rotation = data.get("weekly_rotation") or {}
        if not rotation.get("enabled"):
            return []
        pending = _find(data, rotation.get("current_id"))
        due = parse_utc(rotation["next_at"])
        if pending and pending.get("status") == "planned":
            if now >= due:
                rotation["next_at"] = iso(due + (int((now - due) // ROTATION_INTERVAL) + 1) * ROTATION_INTERVAL)
                save_challenges(paths, data)
            return [pending["challenge_id"]]
        if now < due:
            return []
        cursor = rotation["cursor"]
        payload = copy.deepcopy(rotation["payloads"][cursor % len(rotation["payloads"])])
        ids = {item["challenge_id"] for item in data["challenges"]}
        ids.update(item.get("challenge_id") for item in load_history(paths).get("completed", []))
        payload.update({
            "challenge_id": unique_challenge_id(ids, f"rotation_{cursor}_{now.strftime('%Y%m%d')}"),
            "status": "planned", "start_mode": "immediate", "start_at": "",
            "package_id": "dauerrotation",
        })
        challenge = normalize_challenge(payload)
        validation = validate_challenge(challenge)
        if not validation["valid"]:
            raise ValueError("; ".join(validation["errors"]))
        data["challenges"].append(challenge)
        rotation.update({
            "current_id": challenge["challenge_id"], "cursor": cursor + 1,
            "last_queued_at": iso(now),
            "next_at": iso(due + (int((now - due) // ROTATION_INTERVAL) + 1) * ROTATION_INTERVAL),
        })
        save_challenges(paths, data)
        return [challenge["challenge_id"]]




def scheduler_tick(paths, now=None, executor=None, data_dir=None, active_world="", tz_name=None, online_players=None):
    """One scheduler step (called every 10 s by ha-minecraft).

    Starts due challenges, adds late joiners, counts stats, ends challenges via
    finish_challenge, delivers rewards, expires perks and sends login messages.
    executor(command) -> bool | (bool, output) runs server commands (RCON); tests inject a fake.
    """
    now = to_utc(now)
    summary = {"now": iso(now), "started": [], "ended": [], "recorded": 0, "delivered": [], "waiting": [], "expired_perks": [], "login_messages": 0, "log": []}
    log = summary["log"]
    ensure_migrated(paths)
    if online_players is None and executor is not None:
        ok, output = rewards.run_command(executor, "list")
        online_players = parse_list_output(output) if ok else None
    online = list(online_players or [])
    summary["online"] = online
    # Server commands (grants, perks, trails, login messages) only run when RCON answered `list`
    # (or the caller supplied the online players). Otherwise they wait; nothing is counted as a failed attempt.
    rcon_ready = executor is None or online_players is not None
    summary["rcon_available"] = rcon_ready
    with state_lock(paths):
        if online:
            known_names = {
                str(account.get(key) or "").lower()
                for profile in load_profiles(paths).get("profiles") or []
                for account in profile.get("accounts") or []
                for key in ("name", "server_name")
                if account.get(key)
            }
            unknown = [name for name in online if name.lower() not in known_names]
            if unknown:
                cache = usercache_uuids(paths)
                ensure_profiles_for_accounts(
                    paths,
                    [{"name": name, "uuid": cache.get(name.lower(), ""), "platform": "bedrock" if name.startswith(".") else "java"} for name in unknown],
                )
        profile_data = load_profiles(paths)
        profiles = profile_data.get("profiles") or []
        ops = load_ops(paths)
        challenges = load_challenges(paths)
        challenges_changed = False
        if rcon_ready:
            queue_rotation_due(paths, now)
        challenges = load_challenges(paths)
        # 1. starts
        for challenge in challenges["challenges"]:
            if challenge.get("package_id") == "dauerrotation" and not rcon_ready:
                continue
            if not _start_due(challenge, now):
                continue
            validation = validate_challenge(challenge, profiles)
            if not validation["valid"]:
                message = "; ".join(validation["errors"])
                if challenge.get("last_error") != message:
                    challenge["last_error"] = message
                    challenges_changed = True
                    log.append(f"Start von {challenge.get('challenge_id')} verschoben: {message}")
                continue
            summary["started"].append(challenge["challenge_id"])
        if challenges_changed:
            save_challenges(paths, challenges)
        for challenge_id in list(summary["started"]):
            try:
                start_challenge(paths, challenge_id, profiles, None, now)
                log.append(f"Challenge {challenge_id} gestartet")
            except ValueError as exc:
                summary["started"].remove(challenge_id)
                log.append(f"Start von {challenge_id} fehlgeschlagen: {exc}")
        # 2. participants (late join) + 3. stats
        challenges = load_challenges(paths)
        progress = load_progress(paths)
        progress_before = _fingerprint(progress)
        running = [item for item in challenges["challenges"] if item.get("status") in {"active", "paused"}]
        for challenge in running:
            ensure_participants(progress, challenge, profiles, ops, now)
        if data_dir:
            summary["recorded"], summary["scanned_files"] = _collect_into(progress, challenges["challenges"], profile_data, data_dir, active_world, now)
            if summary["recorded"] and rcon_client.allow_log("challenge-progress", 300):  # at most every 5 min
                log.append(f"{summary['recorded']} Fortschrittsschritt(e) aus Statistiken")
        if any(note_provisional_winner(challenge, progress) for challenge in running if challenge.get("status") == "active"):
            save_challenges(paths, challenges)
        if _fingerprint(progress) != progress_before:  # idle ticks write nothing (SD card friendly)
            save_progress(paths, progress)
        # 4. ends (one completion path)
        for challenge in running:
            reason = _end_due(challenge, progress, now)
            if reason:
                snapshot = finish_challenge(paths, challenge["challenge_id"], now=now, reason=reason)
                summary["ended"].append({"challenge_id": challenge["challenge_id"], "reason": reason, "winner_profile_ids": snapshot.get("winner_profile_ids") or []})
                log.append(f"Challenge {challenge['challenge_id']} beendet ({reason})")
        # 5. rewards, perks, trails
        profile_data = load_profiles(paths)
        resolve = make_player_resolver(profile_data, online if online_players is not None else [])
        state = load_reward_state(paths)
        state_before = _fingerprint(state)
        # Challenges that were already running before reservations existed get their bundle now.
        for challenge in load_challenges(paths)["challenges"]:
            if challenge.get("status") in {"active", "paused"}:
                rewards.choose_bundle(state, challenge)
        meta = state.setdefault("meta", {})
        if rcon_ready:
            if meta.pop("rcon_down_since", None):
                log.append("RCON wieder erreichbar: wartende Belohnungen werden vergeben.")
            result = rewards.process_grants(state, now, executor, resolve, persist=lambda: save_reward_state(paths, state))
            summary["delivered"] = result["delivered"]
            summary["waiting"] = result["waiting"]
            for grant_id in result["failed"] + result["review"]:
                log.append(f"Belohnung {grant_id}: {state['grants'][grant_id].get('last_error')}")
            for grant_id in result["partial"]:
                log.append(f"Belohnung {grant_id}: Teilerfolg ({'; '.join(state['grants'][grant_id].get('partial_errors') or [])})")
            if result["transport_error"]:
                rcon_ready = False
                summary["rcon_available"] = False
                meta["rcon_down_since"] = meta.get("rcon_down_since") or iso(now)
                log.append(f"RCON nicht erreichbar, Belohnungen warten: {result['transport_error']}")
            else:
                summary["expired_perks"] = rewards.expire_perks(state, now, executor)
        elif not meta.get("rcon_down_since"):
            meta["rcon_down_since"] = iso(now)
            log.append("RCON nicht erreichbar (list fehlgeschlagen): Belohnungen, Login-Meldungen und Perk-Ablauf warten.")
        if _fingerprint(state) != state_before:
            save_reward_state(paths, state)
        if executor is not None and rcon_ready:
            for command in rewards.trail_commands(state, now, resolve):
                rewards.run_command(executor, command)
        # 6. login messages: once per player x challenge, remembered persistently
        if executor is not None and online and rcon_ready:
            challenges = load_challenges(paths)
            progress = load_progress(paths)
            notified_changed = False
            by_id = profile_index(profile_data)[0]
            for challenge in challenges["challenges"]:
                if challenge.get("status") != "active":
                    continue
                rows = progress["progress"].get(challenge["challenge_id"]) or {}
                notified = progress["login_notified"].setdefault(challenge["challenge_id"], {})
                for profile_id, row in rows.items():
                    if row.get("excluded") or profile_id in notified:
                        continue
                    player = resolve(profile_id)
                    if not player or not player.get("online") or profile_id not in by_id:
                        continue
                    try:
                        command = login_message_command(challenge, player, tz_name, state)
                    except ValueError:
                        continue
                    ok, _output = rewards.run_command(executor, command)
                    if ok:
                        notified[profile_id] = iso(now)
                        notified_changed = True
                        summary["login_messages"] += 1
            if notified_changed:
                save_progress(paths, progress)
    return summary


# --------------------------------------------------------------------------- migration

_MIGRATION_CHECKED = {}


def _schema_of(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return "corrupt"
    if not isinstance(data, dict):
        return "corrupt"
    return int(data.get("schema_version") or 0)


def migrate_challenge_v1(old, now):
    """v1 challenge -> v2: nothing is lost, removed fields go to legacy, timing stays safe."""
    challenge = normalize_challenge(old, v1_defaults=True)
    for key in RUNTIME_KEYS:
        if has_runtime_value(old.get(key)):
            challenge[key] = copy.deepcopy(old.get(key))
    for key in ("created_at", "updated_at"):
        if old.get(key):
            challenge[key] = old.get(key)
    legacy = challenge.setdefault("legacy", {})
    status = challenge.get("status")
    # The old add-on never evaluated start/end modes. Only keep timers that point to the future.
    if status in {"planned", "draft"} and challenge.get("start_mode") in {"immediate", "scheduled"}:
        start_at = parse_utc(challenge.get("start_at"))
        if challenge["start_mode"] == "immediate" or not start_at or start_at <= now:
            legacy["start_mode_vor_migration"] = challenge["start_mode"]
            challenge["start_mode"] = "manual"
    if status == "active" and challenge.get("end_mode") in {"scheduled", "duration"}:
        end_at = parse_utc(challenge.get("end_at"))
        if not end_at or end_at <= now:
            legacy["end_mode_vor_migration"] = challenge["end_mode"]
            challenge["end_mode"] = "manual"
    legacy["migrated_from_schema"] = 1
    return challenge


def ensure_migrated(paths, now=None):
    """Migrate pre-v2 files once (idempotent). A timestamped backup copy is written first."""
    # Checked once per process and folder; the controller runs every tick as a new process.
    root = str(_paths_root(paths).resolve())
    if _MIGRATION_CHECKED.get(root):
        return {"migrated": False}
    now = to_utc(now)
    with state_lock(paths):
        keys = ("challenges", "progress", "history", "titles", "profiles")
        schemas = {key: _schema_of(paths[key]) for key in keys}
        todo = [key for key, schema in schemas.items() if isinstance(schema, int) and schema < SCHEMA_VERSION]
        if not todo:
            _MIGRATION_CHECKED[root] = True
            return {"migrated": False}
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        backups = []
        # Unreadable files stay untouched; keep a copy because a later save would replace them.
        for key in [key for key, schema in schemas.items() if schema == "corrupt"]:
            source = Path(paths[key])
            backup = source.with_name(f"{source.name}.corrupt-{stamp}.bak")
            if not backup.exists():
                shutil.copy2(source, backup)
                backups.append(backup.name)
        for key in todo:
            source = Path(paths[key])
            backup = source.with_name(f"{source.name}.pre-v2-{stamp}.bak")
            counter = 2
            while backup.exists():
                backup = source.with_name(f"{source.name}.pre-v2-{stamp}-{counter}.bak")
                counter += 1
            shutil.copy2(source, backup)
            backups.append(backup.name)
        if "challenges" in todo:
            data = json.loads(Path(paths["challenges"]).read_text(encoding="utf-8"))
            migrated = [migrate_challenge_v1(item, now) for item in data.get("challenges") or [] if isinstance(item, dict)]
            extra = {k: v for k, v in data.items() if k not in {"challenges", "version", "schema_version"}}
            payload = {"challenges": migrated, "migrated_at": iso(now)}
            if extra:
                payload["legacy"] = extra
            save_challenges(paths, payload)
        if "progress" in todo:
            data = json.loads(Path(paths["progress"]).read_text(encoding="utf-8"))
            for key, default in _empty_progress().items():
                if not isinstance(data.get(key), type(default)):
                    data[key] = copy.deepcopy(default)
            save_progress(paths, data)
        if "history" in todo:
            data = json.loads(Path(paths["history"]).read_text(encoding="utf-8"))
            if not isinstance(data.get("completed"), list):
                data["completed"] = []
            save_history(paths, data)
        if "titles" in todo:
            data = json.loads(Path(paths["titles"]).read_text(encoding="utf-8"))
            if not isinstance(data.get("titles"), dict):
                data["titles"] = {}
            if not isinstance(data.get("rotations"), list):
                data["rotations"] = []
            holders = data.get("holders") if isinstance(data.get("holders"), dict) else {}
            for title, holder in data["titles"].items():
                holders.setdefault(title, [holder] if isinstance(holder, str) else list(holder or []))
            data["holders"] = holders
            save_titles(paths, data)
        if "profiles" in todo:
            data = json.loads(Path(paths["profiles"]).read_text(encoding="utf-8"))
            if not isinstance(data.get("profiles"), list):
                data["profiles"] = []
            save_profiles(paths, data)
        append_event(paths, {"type": "schema_migrated", "from": 1, "to": SCHEMA_VERSION, "files": todo, "backups": backups})
        _MIGRATION_CHECKED[root] = True
        return {"migrated": True, "files": todo, "backups": backups}


# --------------------------------------------------------------------------- overview (pre-v2 UI)

def overview(paths, accounts=None, worlds=None):
    profile_data = ensure_profiles_for_accounts(paths, accounts or [])
    challenges = load_challenges(paths)
    ensure_completed_titles(paths, challenges)
    challenges = load_challenges(paths)
    progress = load_progress(paths)
    history = load_history(paths)
    titles = load_titles(paths)
    profiles = profile_data.get("profiles") or []
    items = [compat_view(item) for item in challenges.get("challenges") or []]
    active = [item for item in items if item.get("status") in {"active", "paused"}]
    planned = [item for item in items if item.get("status") in {"draft", "planned"}]
    completed = [item for item in items if item.get("status") in {"completed", "cancelled"}]
    validations = {item.get("challenge_id"): validate_challenge(item, profiles, worlds or []) for item in challenges.get("challenges") or []}
    return {
        "profiles": profiles,
        "profile_count": len(profiles),
        "active": active,
        "planned": planned,
        "completed": completed,
        "history": history.get("completed") or [],
        "progress": progress.get("progress") or {},
        "titles": titles,
        "validations": validations,
    }


# --------------------------------------------------------------------------- cli

def main(argv):
    if len(argv) >= 3 and argv[1] == "tick":
        data_dir = argv[2]
        active_world = argv[3] if len(argv) >= 4 else ""
        try:
            result = scheduler_tick(data_paths(data_dir), executor=rcon_executor_from_env(), data_dir=data_dir, active_world=active_world)
        except Exception as exc:  # report, never crash the controller loop
            print(json.dumps({"error": str(exc), "log": [f"Challenge-Takt fehlgeschlagen: {exc}"]}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    if len(argv) >= 2 and argv[1] == "collect-stats":
        data_dir = argv[2] if len(argv) >= 3 else "/media/minecraft-java"
        active_world = argv[3] if len(argv) >= 4 else ""
        result = collect_stats_progress(data_paths(data_dir), data_dir, active_world)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    if len(argv) >= 3 and argv[1] == "completion-summary":
        data_dir = argv[2]
        challenge_id = argv[3] if len(argv) >= 4 else ""
        print(json.dumps(completion_summary(data_paths(data_dir), challenge_id), ensure_ascii=False, sort_keys=True))
        return 0
    if len(argv) >= 3 and argv[1] == "completion-lp-commands":
        data_dir = argv[2]
        challenge_id = argv[3] if len(argv) >= 4 else ""
        for command in completion_luckperms_commands(data_paths(data_dir), challenge_id):
            print(command)
        return 0
    if len(argv) >= 5 and argv[1] == "visible-title-commands":
        data_dir = argv[2]
        profile_id = argv[3]
        title = argv[4]
        for command in visible_title_commands(data_paths(data_dir), profile_id, title):
            print(command)
        return 0
    print("usage: challenge_machine.py tick|collect-stats DATA_DIR [ACTIVE_WORLD]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

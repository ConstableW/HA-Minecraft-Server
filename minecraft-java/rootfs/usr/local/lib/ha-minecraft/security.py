#!/usr/bin/env python3
import argparse
import copy
from contextlib import contextmanager
from functools import wraps
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
import plugin_service
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows / Git Bash
    fcntl = None
    import msvcrt


_security_thread_lock = threading.RLock()
_security_lock_local = threading.local()


@contextmanager
def security_lock(paths):
    """Serialize complete read/modify/write operations across threads and processes."""
    lock_path = paths["state"] / "security.lock"
    with _security_thread_lock:
        held = getattr(_security_lock_local, "held", set())
        if lock_path in held:
            yield
            return
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            else:
                if handle.seek(0, os.SEEK_END) == 0:
                    handle.write(b"\0")
                    handle.flush()
                while True:
                    handle.seek(0)
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if exc.errno not in {13, 11, 36}:
                            raise
                        time.sleep(0.05)
            _security_lock_local.held = held | {lock_path}
            try:
                yield
            finally:
                _security_lock_local.held = held
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                else:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def security_locked(paths_index=0):
    def decorate(function):
        @wraps(function)
        def locked(*args, **kwargs):
            paths = args[paths_index] if len(args) > paths_index else kwargs["paths"]
            with security_lock(paths):
                return function(*args, **kwargs)
        return locked
    return decorate

try:
    import yaml
except ImportError:  # pragma: no cover - the add-on image installs python3-yaml
    yaml = None
try:
    import world_manager
except ImportError:  # pragma: no cover
    world_manager = None


MODRINTH_GRIM_VERSIONS = "https://api.modrinth.com/v2/project/grimac/version"
GRIM_ACTIVE = "GrimAC.jar"
GRIM_DISABLED = "GrimAC.jar.disabled"
GRIM_DOWNLOAD = ".GrimAC.jar.download"
GRIM_PATTERNS = (
    r"^GrimAC(?:[-_.].*)?\.jar$",
    r"^grimac(?:[-_.].*)?\.jar$",
    r"^grim(?:[-_.].*)?\.jar$",
    r"^Grim[-_.].*\.jar$",
)
MIN_GRIM_JAR_BYTES = 100_000
DEFAULT_EVENT_LIMIT = 500
MAX_YAML_BYTES = 512 * 1024
CRITICAL_GRIM_PATTERNS = {
    "packet_events_load": r"Failed to load PacketEventsInit",
    "packet_manager": r"Failed to start PacketManager",
    "packet_registration": r"Failed to register packets",
    "commands": r"Failed to register commands",
    "server_version_fallback": r"We will assume the Server version is V_1_8_8",
}
# Embedded PacketEvents/cloud too old for the running server (seen on Purpur 26.3).
# Only meaningful together with a trusted critical Grim line; see parse_grim_runtime_status.
GRIM_SERVER_TOO_NEW_PATTERN = (r"NMS_ITEM_STACK_CLASS\"?\s+is null"
                               r"|Couldn't find asBukkitCopy or asCraftMirror method on CraftItemStack")
GRIM_SERVER_TOO_NEW_TEXT = "Server-Version zu neu für diese Grim-Version"


def log(message):
    print(f"[security] {message}", file=sys.stderr, flush=True)


def now_stamp():
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def iso_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bool_option(options, key, default=False):
    return bool(options.get(key, default))


def int_option(options, key, default, minimum=None, maximum=None):
    try:
        value = int(options.get(key, default))
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(value, minimum)
    if maximum is not None:
        value = min(value, maximum)
    return value


def option_text(options, key, default=""):
    value = options.get(key, default)
    return str(value if value is not None else default).strip()



# A release may only be pinned here after compatibility/integrity verification.
# No verified build is documented yet; automatic first installation stays blocked.
VERIFIED_GRIM_BUILD = None
ANTICHEAT_PROFILES = {
    "off": {"enabled": False, "alert_vl": 5, "learning_days": 7},
    "balanced": {"enabled": True, "alert_vl": 5, "learning_days": 7},
    "strict": {"enabled": True, "alert_vl": 3, "learning_days": 7},
}


def effective_anticheat_config(options):
    """Pure policy: protection can be disabled, thresholds tightened; no weaker policy.

    Stored options remain untouched. Enabling beta, updates, public alerts or kicks
    cannot weaken balanced/off. Strict kicks need the future context gate as well.
    """
    result = dict(options)
    name = options.get("anticheat_profile", "balanced")
    if name not in ANTICHEAT_PROFILES:
        raise ValueError("Invalid anticheat_profile")
    policy = ANTICHEAT_PROFILES[name]
    result["anticheat_profile"] = name
    result["security_enabled"] = policy["enabled"] and bool_option(options, "security_enabled", True)
    result["grim_auto_update"] = False
    result["grim_auto_compatible_beta"] = False
    result["grim_update_channel"] = "stable"
    result["grim_public_alerts"] = False
    result["rcon_alert_target"] = options.get("rcon_alert_target", "off") if options.get("rcon_alert_target") in {"ops", "named_players"} else "off"
    result["xray_suspicion_rcon_alerts"] = False
    result["grim_kick_enabled"] = bool(result["security_enabled"] and name == "strict" and options.get("grim_kick_enabled", False))
    result["anti_xray_engine_mode"] = 3 if int_option(options, "anti_xray_engine_mode", 2) == 3 else 2
    result["grim_public_alert_threshold"] = min(policy["alert_vl"], int_option(options, "grim_public_alert_threshold", policy["alert_vl"], 1))
    result["grim_public_alert_interval"] = min(policy["alert_vl"], int_option(options, "grim_public_alert_interval", policy["alert_vl"], 1))
    result["grim_remove_violations_after"] = 300
    result["anticheat_learning_days"] = policy["learning_days"]
    result["grim_context_policy"] = dict(GRIM_CONTEXT_POLICY)
    return result


# --------------------------------------------------------------------------- Etappe 3: sanction context
GRIM_CONTEXT_POLICY = {"window_seconds": 30, "minimum_windows": 3,
                       "horizon_seconds": 300, "minimum_check_families": 2,
                       "maximum_event_age_seconds": 10, "cooldown_seconds": 300,
                       "join_respawn_world_grace_seconds": 30,
                       "require_confirmed_java": True}
# Additional fail-closed limits for the live context signals.
SANCTION_CONTEXT_LIMITS = {
    "context_sample_max_age_seconds": 60,
    "performance_sample_max_age_seconds": 60,
    "minimum_tps": 19.0,
    "maximum_mspt": 50.0,
    "maximum_ping_ms": 300,
    "lag_quiet_seconds": 300,
    "clock_tolerance_seconds": 5,
    "bedrock_marker_retention_seconds": 7 * 86400,
    "player_retention_seconds": 2 * 86400,
    "max_events_per_player": 200,
}
LEARNING_PHASE_DAYS = ANTICHEAT_PROFILES["strict"]["learning_days"]
FLOODGATE_UUID_PREFIX = "00000000-0000-0000-"
SANCTION_CONTEXT_REASONS = {
    "context_confirmed": "Alle Kontexte positiv bestaetigt",
    "profile_invalid": "Ungueltiges Anticheat-Profil",
    "profile_not_strict": "Nur das Profil strict darf Addon-Kicks anfragen",
    "grim_kick_disabled": "Security/Grim/grim_kick_enabled aus",
    "invalid_player": "Ungueltiger Spielername",
    "clock_rollback": "Zeitruecksprung erkannt",
    "learning_phase_inactive": "Lernphase nicht aktiv (Grim fehlt oder Profil aus)",
    "grim_not_running": "Grim laeuft nicht (Start fehlgeschlagen, z. B. Server-Version zu neu)",
    "learning_phase_active": "Lernphase (7 Tage) laeuft: nur Beobachtung",
    "player_session_unknown": "Keine bestaetigte Join-Sitzung des Spielers",
    "bedrock_prefix_unknown": "Floodgate-Praefix nicht ermittelbar",
    "bedrock_floodgate_prefix": "Floodgate-Namenspraefix",
    "bedrock_floodgate_uuid": "Floodgate-UUID-Muster",
    "bedrock_geyser_detected": "Geyser-/Floodgate-Zuordnung im Log",
    "bedrock_bridge_reported": "Bridge meldet Bedrock/Geyser/Floodgate",
    "java_unconfirmed_no_uuid": "Keine authentifizierte UUID",
    "java_unconfirmed_uuid_version": "UUID ist keine Online-Mode-UUID (v4)",
    "java_unconfirmed_offline_mode": "online-mode nicht bestaetigt",
    "client_context_missing": "Kein aktueller Bridge-Clientkontext",
    "java_unconfirmed": "Bridge bestaetigt keinen Java-Client",
    "bypass_unconfirmed": "Bypass-Freiheit nicht bestaetigt",
    "bypass_operator": "Spieler ist Operator",
    "bypass_exempt": "Bridge meldet Bypass/Operator",
    "ping_unconfirmed": "Ping unbekannt",
    "ping_high": "Ping zu hoch",
    "server_lag": "Server-Lag erkannt",
    "lag_unconfirmed": "Keine aktuelle TPS/MSPT-Angabe",
    "join_grace": "Join-Schonzeit",
    "respawn_grace": "Respawn-Schonzeit",
    "world_change_grace": "Weltwechsel-Schonzeit des Spielers",
    "world_state_unknown": "Welt-/Serverzustand nicht ermittelbar",
    "world_change_active": "Weltwechsel/Weltaktion laeuft oder ist vorgemerkt",
    "backup_active": "Backup/Restore/Export laeuft",
    "server_state_unconfirmed": "Server nicht bestaetigt im Zustand running",
    "no_evidence": "Keine verwertbaren Grim-Ereignisse",
    "event_stale": "Ausloesendes Ereignis aelter als 10 s",
    "insufficient_windows": "Weniger als 3 Fenster mit Verstoessen in 300 s",
    "insufficient_check_families": "Weniger als 2 Checkfamilien",
}
GRIM_CHECK_FAMILIES = (
    ("combat", ("reach", "killaura", "hitbox", "aim", "autoclicker", "badaura")),
    ("world", ("scaffold", "fastbreak", "place", "nuker", "break")),
    ("packet", ("timer", "badpackets", "packetorder", "post", "crash", "multiactions", "transaction", "inventory")),
    ("movement", ("simulation", "fly", "flight", "speed", "groundspoof", "nofall", "phase", "elytra", "jesus",
                  "step", "vehicle", "entitycontrol", "noslow", "velocity", "knockback")),
)
AUTH_LINE_RE = re.compile(
    r"\[\d{2}:\d{2}:\d{2}(?: INFO\]|\] \[User Authenticator #\d+/INFO\]):\s*"
    r"UUID of player (?P<player>[A-Za-z0-9_.]{1,32}) is "
    r"(?P<uuid>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
# Negative (blocking) signals may come from any line: forging one only prevents kicks.
BEDROCK_MARKER_PATTERNS = (
    re.compile(r"\[Geyser-[A-Za-z]+\] (?P<display>.+?) \(logged in as: (?P<server>[A-Za-z0-9_.]{1,32})\) has connected to the Java server"),
    re.compile(r"\[floodgate\] Floodgate player logged in as (?P<server>[A-Za-z0-9_.]{1,32}) joined"),
    re.compile(r"\[Geyser-[A-Za-z]+\] Player connected with username (?P<display>.+?)(?: \(\d+\))?$"),
)
LOG_TIME_RE = re.compile(r"\[(\d{2}):(\d{2}):(\d{2})[\] ]")


class SanctionContextDecision(dict):
    """Machine readable gate result; truthy only when every context is confirmed."""

    def __bool__(self):
        return self.get("ready") is True


def security_now():
    """Injectable wall clock for the sanction context (tests replace it)."""
    return time.time()


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if value == value and value not in (float("inf"), float("-inf")) else None


def _state_path(paths, key, name):
    return paths.get(key) or paths["state"] / name


def grim_check_family(check):
    lowered = re.sub(r"[^a-z0-9]", "", str(check or "").lower())
    for family, tokens in GRIM_CHECK_FAMILIES:
        if lowered and any(token in lowered for token in tokens):
            return family
    return None


def log_line_epoch(line, now):
    """Server log time (HH:MM:SS, container local time) as epoch relative to now."""
    match = LOG_TIME_RE.match(str(line or ""))
    if not match:
        return None
    hour, minute, second = (int(part) for part in match.groups())
    if hour > 23 or minute > 59 or second > 60:
        return None
    local = time.localtime(now)
    try:
        epoch = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, hour, minute, min(second, 59), 0, 0, -1))
    except (OverflowError, ValueError):
        return None
    if epoch > now + SANCTION_CONTEXT_LIMITS["clock_tolerance_seconds"]:
        epoch -= 86400  # Line from before midnight; latest.log rotates daily.
    return float(epoch)


def read_sanction_context(paths):
    data = safe_read_json(_state_path(paths, "sanction_context", "sanction-context.json"), {})
    for key in ("players", "server", "bedrock_names"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def write_sanction_context(paths, data):
    atomic_write_json(_state_path(paths, "sanction_context", "sanction-context.json"), data)


def _context_entry(store, player, create=False):
    key = player.lower()
    entry = store["players"].get(key)
    if not isinstance(entry, dict):
        if not create:
            return None
        entry = {"player": player, "online": False, "violations": [], "grace": []}
        store["players"][key] = entry
    return entry


def _add_grace(entry, kind, epoch):
    grace = entry.get("grace") if isinstance(entry.get("grace"), list) else []
    grace.append({"kind": kind, "epoch": epoch})
    entry["grace"] = grace[-50:]


def _prune_context(store, now):
    limits = SANCTION_CONTEXT_LIMITS
    keep_after = now - GRIM_CONTEXT_POLICY["horizon_seconds"] - GRIM_CONTEXT_POLICY["join_respawn_world_grace_seconds"]
    for key, entry in list(store["players"].items()):
        if not isinstance(entry, dict):
            store["players"].pop(key, None)
            continue
        entry["violations"] = [item for item in entry.get("violations") or []
                               if isinstance(item, dict) and (_number(item.get("epoch")) or 0) >= keep_after
                               ][-limits["max_events_per_player"]:]
        entry["grace"] = [item for item in entry.get("grace") or []
                          if isinstance(item, dict) and (_number(item.get("epoch")) or 0) >= keep_after]
        context = entry.get("context") if isinstance(entry.get("context"), dict) else {}
        activity = max([_number(entry.get(name)) or 0 for name in ("login_epoch", "join_epoch")]
                       + [_number(context.get("epoch")) or 0]
                       + [_number(item.get("epoch")) or 0 for item in entry["violations"]])
        if now - activity > limits["player_retention_seconds"]:
            store["players"].pop(key, None)
    store["bedrock_names"] = {name: epoch for name, epoch in store["bedrock_names"].items()
                              if now - (_number(epoch) or 0) <= limits["bedrock_marker_retention_seconds"]}


def _apply_bridge_context(store, payload, epoch):
    if not isinstance(payload, dict):
        return False
    kind = payload.get("type")
    if kind == "server_performance":
        store["server"]["performance"] = {"epoch": epoch, "tps": _number(payload.get("tps")),
                                          "mspt": _number(payload.get("mspt"))}
        return True
    if kind not in {"player_context", "player_respawn", "player_world_change", "player_join"}:
        return False
    player = safe_player(payload.get("player"))
    if not player:
        return False
    entry = _context_entry(store, player, create=True)
    if kind == "player_context":
        sample = {"epoch": epoch}
        for key in ("platform", "uuid"):
            value = payload.get(key)
            sample[key] = value.strip().lower() if isinstance(value, str) and value.strip() else None
        for key in ("floodgate", "geyser", "exempt", "op"):
            sample[key] = payload.get(key) if isinstance(payload.get(key), bool) else None
        ping = _number(payload.get("ping_ms"))
        sample["ping_ms"] = ping if ping is not None and ping >= 0 else None
        entry["context"] = sample
    elif kind == "player_join":
        entry["online"] = True
        entry["join_epoch"] = epoch
        _add_grace(entry, "join", epoch)
    else:
        _add_grace(entry, "respawn" if kind == "player_respawn" else "world_change", epoch)
    return True


def _apply_context_line(store, text, epoch):
    auth = AUTH_LINE_RE.fullmatch(text)
    if auth:
        # A new authenticated login starts a fresh session; older evidence is dropped.
        player = auth.group("player")
        store["players"][player.lower()] = {"player": player, "uuid": auth.group("uuid").lower(),
                                            "login_epoch": epoch, "online": True,
                                            "violations": [], "grace": []}
        return True
    for pattern in BEDROCK_MARKER_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        names = set()
        groups = match.groupdict()
        if groups.get("server"):
            names.add(groups["server"].lower())
        if groups.get("display"):
            base = groups["display"].strip().replace(" ", "_").lower()
            names.update({base, "." + base})
        names = {name for name in names if re.fullmatch(r"[a-z0-9_.]{1,32}", name)}
        for name in names:
            store["bedrock_names"][name] = max(epoch, _number(store["bedrock_names"].get(name)) or 0)
        return bool(names)
    body = trusted_server_log_body(text)
    if body is None:
        return False
    joined = re.fullmatch(r"(?P<player>[A-Za-z0-9_.]{1,32}) joined the game", body)
    if joined:
        entry = _context_entry(store, joined.group("player"), create=True)
        entry["online"] = True
        entry["join_epoch"] = epoch
        _add_grace(entry, "join", epoch)
        return True
    left = re.fullmatch(r"(?P<player>[A-Za-z0-9_.]{1,32}) left the game", body)
    if left:
        store["players"].pop(left.group("player").lower(), None)
        return True
    if body.startswith("Can't keep up!"):
        store["server"]["lag_epoch"] = max(epoch, _number(store["server"].get("lag_epoch")) or 0)
        return True
    if body.startswith("[HAMinecraftBridge] "):
        try:
            payload = json.loads(body[len("[HAMinecraftBridge] "):])
        except json.JSONDecodeError:
            return False
        return _apply_bridge_context(store, payload, epoch)
    return False


def context_line_candidate(line):
    return any(marker in line for marker in ("UUID of player ", " joined the game", " left the game",
                                             "Can't keep up!", "[HAMinecraftBridge] ", "[Geyser-", "[floodgate]"))


@security_locked(0)
def record_context_line(paths, line, now=None):
    """Feed one server log line into the persistent sanction context store."""
    now = float(security_now() if now is None else now)
    text = str(line or "").rstrip("\r\n")
    epoch = log_line_epoch(text, now)
    if epoch is None:
        return False
    store = read_sanction_context(paths)
    if not _apply_context_line(store, text, epoch):
        return False
    _prune_context(store, now)
    write_sanction_context(paths, store)
    return True


@security_locked(0)
def record_context_violation(paths, player, check, epoch, now=None):
    """Grim evidence with its log time; events without a trustworthy time never count."""
    epoch = _number(epoch)
    name = safe_player(player)
    if epoch is None or not name:
        return False
    now = float(security_now() if now is None else now)
    store = read_sanction_context(paths)
    entry = _context_entry(store, name, create=True)
    violations = entry.get("violations") if isinstance(entry.get("violations"), list) else []
    violations.append({"epoch": epoch, "check": normalize_check_name(check), "family": grim_check_family(check)})
    entry["violations"] = violations
    _prune_context(store, now)
    write_sanction_context(paths, store)
    return True


def _learning_view(state, now, reason=None):
    tolerance = SANCTION_CONTEXT_LIMITS["clock_tolerance_seconds"]
    started = _number(state.get("started_epoch"))
    last_seen = _number(state.get("last_seen_epoch"))
    active = bool(state.get("active")) and started is not None
    ends = started + LEARNING_PHASE_DAYS * 86400 if active else None
    rollback = (last_seen is not None and now + tolerance < last_seen) or (active and now + tolerance < started)
    complete = bool(active and not rollback and now >= ends)
    if rollback:
        reason = "clock_rollback"
    elif reason is None:
        reason = "inactive" if not active else "complete" if complete else "learning"
    return {"active": active, "learning": bool(active and not complete), "complete": complete,
            "started_epoch": started, "ends_epoch": ends, "last_seen_epoch": last_seen,
            "learning_days": LEARNING_PHASE_DAYS, "start_reason": state.get("start_reason"),
            "reason": reason}


def learning_phase_status(paths, now=None):
    """Read-only view of the persisted learning phase."""
    now = float(security_now() if now is None else now)
    return _learning_view(safe_read_json(_state_path(paths, "learning_phase", "sanction-learning.json"), {}), now)


@security_locked(0)
def observe_learning_phase(paths, options, now=None):
    """Start/stop the persistent 7-day learning phase.

    It starts at the first observation with an active profile (balanced/strict),
    Security and Grim enabled and an active Grim JAR. Profile off, Security/Grim
    disabled or a missing Grim JAR end the record; the next activation restarts it.
    A clock behind the stored high-water mark fails closed and writes nothing.
    """
    now = float(security_now() if now is None else now)
    path = _state_path(paths, "learning_phase", "sanction-learning.json")
    state = safe_read_json(path, {})
    view = _learning_view(state, now)
    if view["reason"] == "clock_rollback":
        return view
    try:
        effective = effective_anticheat_config(options)
    except ValueError:
        effective = {"security_enabled": False}
    wanted = bool(effective.get("security_enabled") and bool_option(effective, "grim_enabled", True)
                  and str(effective.get("server_type", "PAPER")).upper() != "VANILLA"
                  and find_grim_jars(paths["plugins"]))
    updated = dict(state)
    if not wanted:
        if state.get("active") or not state:
            updated = {"active": False, "started_epoch": None, "start_reason": None,
                       "ended_epoch": now if state.get("active") else state.get("ended_epoch")}
    elif not view["active"]:
        updated = {"active": True, "started_epoch": now,
                   "start_reason": "reactivated" if state else "first_activation"}
    updated["version"] = 1
    updated["last_seen_epoch"] = max(now, _number(state.get("last_seen_epoch")) or now)
    if updated != state:
        atomic_write_json(path, updated)
    return _learning_view(updated, now)


def _floodgate_prefixes(paths):
    prefixes = {"."}
    config = paths["plugins"] / "floodgate" / "config.yml"
    if config.exists():
        try:
            data = safe_load_yaml(config)
        except Exception:
            return None
        prefix = data.get("username-prefix", ".")
        if not isinstance(prefix, str):
            return None
        if prefix:
            prefixes.add(prefix)
    return prefixes


def _server_property(paths, key):
    try:
        text = (paths["data"] / "server.properties").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        match = re.match(r"\s*([^\s=:#!]+)\s*[=:]\s*(.*?)\s*$", line)
        if match and match.group(1) == key:
            return match.group(2).strip().lower()
    return None


def _java_client_reason(paths, store, entry, name, now):
    prefixes = _floodgate_prefixes(paths)
    if prefixes is None:
        return "bedrock_prefix_unknown"
    if any(name.lower().startswith(prefix.lower()) for prefix in prefixes if prefix):
        return "bedrock_floodgate_prefix"
    sample = entry.get("context") if isinstance(entry.get("context"), dict) else None
    uuid_value = str(entry.get("uuid") or "").lower()
    known_uuids = {uuid_value, str((sample or {}).get("uuid") or "")} - {""}
    if any(value.startswith(FLOODGATE_UUID_PREFIX) for value in known_uuids):
        return "bedrock_floodgate_uuid"
    if name.lower() in store["bedrock_names"]:
        return "bedrock_geyser_detected"
    if sample and (sample.get("floodgate") is True or sample.get("geyser") is True or sample.get("platform") == "bedrock"):
        return "bedrock_bridge_reported"
    if not uuid_value:
        return "java_unconfirmed_no_uuid"
    try:
        version = uuid.UUID(uuid_value).version
    except ValueError:
        return "java_unconfirmed_no_uuid"
    if version != 4:
        return "java_unconfirmed_uuid_version"
    if _server_property(paths, "online-mode") != "true":
        return "java_unconfirmed_offline_mode"
    sample_epoch = _number((sample or {}).get("epoch"))
    login_epoch = _number(entry.get("login_epoch")) or 0
    if (sample_epoch is None or sample_epoch < login_epoch
            or now - sample_epoch > SANCTION_CONTEXT_LIMITS["context_sample_max_age_seconds"]
            or sample_epoch > now + SANCTION_CONTEXT_LIMITS["clock_tolerance_seconds"]):
        return "client_context_missing"
    if (sample.get("platform") != "java" or sample.get("floodgate") is not False
            or sample.get("geyser") is not False or sample.get("uuid") != uuid_value):
        return "java_unconfirmed"
    return None


def _bypass_reason(paths, entry, name):
    try:
        ops = json.loads((paths["data"] / "ops.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "bypass_unconfirmed"
    if not isinstance(ops, list):
        return "bypass_unconfirmed"
    uuid_value = str(entry.get("uuid") or "").lower()
    for item in ops:
        if not isinstance(item, dict):
            return "bypass_unconfirmed"
        if str(item.get("name") or "").lower() == name.lower() or (uuid_value and str(item.get("uuid") or "").lower() == uuid_value):
            return "bypass_operator"
    sample = entry.get("context") or {}
    if sample.get("exempt") is True or sample.get("op") is True:
        return "bypass_exempt"
    if sample.get("exempt") is not False or sample.get("op") is not False:
        return "bypass_unconfirmed"
    return None


def _lag_reason(store, entry, now):
    limits = SANCTION_CONTEXT_LIMITS
    ping = _number((entry.get("context") or {}).get("ping_ms"))
    if ping is None:
        return "ping_unconfirmed"
    if ping > limits["maximum_ping_ms"]:
        return "ping_high"
    lag_epoch = _number(store["server"].get("lag_epoch"))
    if lag_epoch is not None and now - lag_epoch <= limits["lag_quiet_seconds"]:
        return "server_lag"
    performance = store["server"].get("performance") if isinstance(store["server"].get("performance"), dict) else {}
    epoch = _number(performance.get("epoch"))
    tps = _number(performance.get("tps"))
    if (epoch is None or tps is None or now - epoch > limits["performance_sample_max_age_seconds"]
            or epoch > now + limits["clock_tolerance_seconds"]):
        return "lag_unconfirmed"
    mspt = _number(performance.get("mspt"))
    if tps < limits["minimum_tps"] or (mspt is not None and mspt > limits["maximum_mspt"]):
        return "server_lag"
    return None


def _grace_starts(entry):
    starts = [("join", _number(entry.get("join_epoch")))]
    starts += [(str(item.get("kind")), _number(item.get("epoch"))) for item in entry.get("grace") or [] if isinstance(item, dict)]
    return [(kind, epoch) for kind, epoch in starts if epoch is not None]


def _grace_reason(entry, now):
    grace = GRIM_CONTEXT_POLICY["join_respawn_world_grace_seconds"]
    for kind in ("join", "respawn", "world_change"):
        if any(start_kind == kind and now - epoch < grace for start_kind, epoch in _grace_starts(entry)):
            return f"{kind}_grace"
    return None


def _world_backup_reason(paths):
    try:
        runtime = Path(os.environ.get("RUNTIME_DATA_DIR", "/data"))
        if not runtime.is_dir():
            return "world_state_unknown"
        if ((runtime / ".ha-world-operation-lock").exists() or (runtime / ".ha-world-trash-journal.json").exists()
                or any(runtime.glob(".ha-world-activation-*.json"))):
            return "world_change_active"
        if Path(os.environ.get("MINECRAFT_PENDING_SLOT_FILE", "/tmp/ha-minecraft-pending-slot")).exists():
            return "world_change_active"
        queue = Path(os.environ.get("MINECRAFT_COMMAND_DIR", "/tmp/ha-minecraft-commands"))
        for path in (sorted(queue.glob("*.json")) if queue.is_dir() else []):
            try:
                command = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue  # Consumed by the controller meanwhile.
            except ValueError:
                return "world_state_unknown"
            if not isinstance(command, dict):
                return "world_state_unknown"
            if command.get("action") in {"world.activate", "world_slot"}:
                return "world_change_active"
        backup_dir = Path(os.environ.get("BACKUP_DIR", str(paths["data"] / "backups")))
        if (backup_dir / ".operation-lock").exists():
            return "backup_active"
        control = Path(os.environ.get("MINECRAFT_CONTROL_STATE_FILE", "/tmp/ha-minecraft-control-state"))
        state = control.read_text(encoding="utf-8").strip() if control.is_file() else ""
    except OSError:
        return "world_state_unknown"
    return None if state == "running" else "server_state_unconfirmed"


def _evidence_reason(entry, now):
    policy = GRIM_CONTEXT_POLICY
    tolerance = SANCTION_CONTEXT_LIMITS["clock_tolerance_seconds"]
    grace = policy["join_respawn_world_grace_seconds"]
    starts = [epoch for _kind, epoch in _grace_starts(entry)]
    login_epoch = _number(entry.get("login_epoch")) or 0
    events = []
    for item in entry.get("violations") or []:
        epoch = _number(item.get("epoch")) if isinstance(item, dict) else None
        if epoch is None:
            continue
        if epoch > now + tolerance:
            return "clock_rollback"
        if now - epoch > policy["horizon_seconds"] or epoch < login_epoch:
            continue
        if any(0 <= epoch - start < grace for start in starts):
            continue  # Violations during join/respawn/world-change grace never count.
        events.append((epoch, item.get("family")))
    if not events:
        return "no_evidence"
    if now - max(epoch for epoch, _family in events) > policy["maximum_event_age_seconds"]:
        return "event_stale"
    windows = {int(max(0.0, now - epoch) // policy["window_seconds"]) for epoch, _family in events}
    if len(windows) < policy["minimum_windows"]:
        return "insufficient_windows"
    if len({family for _epoch, family in events if family}) < policy["minimum_check_families"]:
        return "insufficient_check_families"
    return None


def _sanction_context_reason(paths, options, player, now):
    try:
        effective = effective_anticheat_config(options)
    except ValueError:
        return "profile_invalid"
    if effective["anticheat_profile"] != "strict":
        return "profile_not_strict"
    if not (effective["security_enabled"] and bool_option(effective, "grim_enabled", True) and effective["grim_kick_enabled"]):
        return "grim_kick_disabled"
    name = safe_player(player)
    if not name:
        return "invalid_player"
    # Grim failed to start (e.g. server version too new): no sanctions on stale/foreign signals.
    if parse_grim_runtime_status(paths).get("healthy") is False:
        return "grim_not_running"
    learning = observe_learning_phase(paths, effective, now)
    if learning["reason"] == "clock_rollback":
        return "clock_rollback"
    if not learning["active"]:
        return "learning_phase_inactive"
    if not learning["complete"]:
        return "learning_phase_active"
    store = read_sanction_context(paths)
    entry = store["players"].get(name.lower())
    if not isinstance(entry, dict) or not entry.get("online") or _number(entry.get("join_epoch")) is None:
        return "player_session_unknown"
    for check in (lambda: _java_client_reason(paths, store, entry, name, now),
                  lambda: _bypass_reason(paths, entry, name),
                  lambda: _lag_reason(store, entry, now),
                  lambda: _grace_reason(entry, now),
                  lambda: _world_backup_reason(paths),
                  lambda: _evidence_reason(entry, now)):
        reason = check()
        if reason:
            return reason
    return "context_confirmed"


@security_locked(0)
def sanction_context_ready(paths, options, player):
    """Etappe 3 gate of the shared sanction path; fail closed on any missing signal.

    Returns a SanctionContextDecision (dict, truthy only if every context is
    positively confirmed) with a machine readable ``reason``. Xray never reaches it.
    """
    now = float(security_now())
    reason = _sanction_context_reason(paths, options, player, now)
    return SanctionContextDecision(ready=reason == "context_confirmed", reason=reason,
                                   player=safe_player(player), evaluated_epoch=now)


def sanction_context_status(options, paths):
    """Read-only summary for status/logs; no UI is attached in this stage."""
    return {"learning_phase": learning_phase_status(paths),
            "policy": dict(GRIM_CONTEXT_POLICY),
            "limits": dict(SANCTION_CONTEXT_LIMITS),
            "reason_codes": sorted(SANCTION_CONTEXT_REASONS)}


def runtime_data_paths(options, paths):
    if str(options.get("server_type", "PAPER")).upper() == "VANILLA":
        result = dict(paths)
        result["data"] = Path(os.environ.get("RUNTIME_DATA_DIR", "/data"))
        return result
    return paths


def active_world_name(options, data_dir=None):
    if world_manager is not None and data_dir is not None:
        try:
            return world_manager.resolve(options, data_dir).get("folder") or "world"
        except Exception:
            pass
    return option_text(options, "active_world", "") or option_text(options, "level_name", "world") or "world"


def data_paths(data_dir):
    root = Path(data_dir).resolve()
    state = root / "security"
    plugins = root / "plugins"
    return {
        "data": root,
        "plugins": plugins,
        "disabled_plugins": root / "plugins-disabled",
        "state": state,
        "state_file": state / "security-state.json",
        "events": state / "grim-events.jsonl",
        "grim_state": state / "grim-score.json",
        "grim_cursor": state / "grim-log-cursor.json",
        "alerts_state": state / "security-alerts.json",
        "autokick_config": state / "security-autokick-config.json",
        "combination_stats": state / "security-combination-stats.json",
        "xray_state": state / "xray-suspicion.json",
        "xray_rules": state / "xray-rules.json",
        "sanction_context": state / "sanction-context.json",
        "learning_phase": state / "sanction-learning.json",
        "backups": state / "backups",
        "plugin_backups": plugins / ".security-backups",
        "punishments": plugins / "GrimAC" / "punishments.yml",
    }


def safe_load_yaml(path):
    if yaml is None:
        raise RuntimeError("PyYAML is required")
    if not path.is_file():
        return {}
    if path.stat().st_size > MAX_YAML_BYTES:
        raise RuntimeError(f"{path.name} is too large")
    with path.open("r", encoding="utf-8-sig") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise RuntimeError(f"{path.name} must contain a YAML mapping")
    return data


def atomic_write_text(path, text):
    # Existing ingress/CLI callers clear the display through this API. Protect
    # that replacement with the same lock as appending and trimming events.
    if path.name == "grim-events.jsonl":
        with security_lock({"state": path.parent.resolve()}):
            _atomic_write_text(path, text)
    else:
        _atomic_write_text(path, text)


def _atomic_write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
        handle.write(text)
    # Windows may reject simultaneous replacements of the same destination.
    # Security transactions also hold the process lock around their writes.
    with _security_thread_lock:
        os.replace(handle.name, path)


def atomic_write_json(path, payload):
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def backup_file(path, backup_dir, keep=10):
    if not path.is_file():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{path.stem}-{now_stamp()}{path.suffix}"
    shutil.copy2(path, target)
    backups = sorted(backup_dir.glob(f"{path.stem}-*{path.suffix}"), key=lambda item: item.stat().st_mtime, reverse=True)
    for old in backups[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    return target


def dump_yaml(data):
    if yaml is None:
        raise RuntimeError("PyYAML is required")
    return yaml.safe_dump(data, allow_unicode=True, default_flow_style=False, sort_keys=False)


def read_anti_xray_values(path):
    if not path.is_file():
        return {}
    try:
        anti = safe_load_yaml(path).get("anticheat", {}).get("anti-xray", {})
        mapping = {"enabled": "enabled", "engine-mode": "engine_mode", "use-permission": "use_permission"}
        result = {target: anti[key] for key, target in mapping.items() if key in anti}
        for key in ("hidden-blocks", "replacement-blocks"):
            if key in anti:
                result[key.replace("-", "_") + "_count"] = len(anti[key]) if isinstance(anti[key], list) else 0
        return result
    except (OSError, RuntimeError, AttributeError, TypeError, yaml.YAMLError):
        return {"enabled": None, "engine_mode": None}


def paper_world_targets(options, paths):
    level = active_world_name(options, paths["data"])
    root = paths["data"]
    targets = [(root / "config/paper-world-defaults.yml", "default"),
               (root / level / "paper-world.yml", "overworld")]
    for dimension, suffix in (("nether", "the_nether"), ("end", "the_end")):
        nested = root / level / "dimensions/minecraft" / suffix / "paper-world.yml"
        split = root / (level + ("_nether" if dimension == "nether" else "_the_end")) / "paper-world.yml"
        # Cover both layouts when both exist; otherwise choose the active layout.
        candidates = [p for p in (nested, split) if p.parent.is_dir()]
        for path in candidates or [split]:
            targets.append((path, dimension))
    return targets


def anti_xray_status(options, paths):
    options = effective_anticheat_config(options)
    supported = str(options.get("server_type", "PAPER")).upper() in {"PAPER", "PURPUR"}
    requested = supported and options["security_enabled"] and bool_option(options, "anti_xray_enabled", True)
    defaults = read_anti_xray_values(paths["data"] / "config/paper-world-defaults.yml")
    worlds = {}
    for path, dimension in paper_world_targets(options, paths):
        if dimension == "default":
            continue
        values = dict(defaults)
        values.update(read_anti_xray_values(path))
        worlds[str(path.relative_to(paths["data"]))] = {**values, "dimension": dimension}
    active = [v for v in worlds.values() if v["dimension"] == "overworld"]
    effective = active[0] if active else defaults
    def protected(values):
        enabled = values.get("enabled") is True and values.get("engine_mode") in {1, 2, 3}
        if values.get("engine_mode") in {2, 3}:
            enabled = enabled and bool(values.get("hidden_blocks_count") and values.get("replacement_blocks_count"))
        return bool(enabled)
    required_worlds = [v for v in worlds.values() if v["dimension"] == "overworld" or
                       (v["dimension"] == "nether" and bool_option(options, "anti_xray_manage_nether", True)) or
                       (v["dimension"] == "end" and bool_option(options, "anti_xray_manage_end", False))]
    valid = bool(required_worlds) and all(protected(v) for v in required_worlds)
    return {"requested": requested, "configured": bool(requested and valid),
            "effective_config_resolved": bool(effective), "runtime_active": None, "effective_enabled": effective.get("enabled"),
            "effective_engine_mode": effective.get("engine_mode"), "engine_mode": options["anti_xray_engine_mode"],
            "active_world": active_world_name(options, paths["data"]), "worlds": worlds,
            "hidden_blocks_count": effective.get("hidden_blocks_count", 0),
            "replacement_blocks_count": effective.get("replacement_blocks_count", 0),
            "config_files": [str(Path("config/paper-world-defaults.yml"))] + list(worlds), "restart_required": bool(safe_read_json(paths["state"] / "anti-xray-managed.json", {}).get("restart_required")),
            "warnings": [] if valid or not requested else ["Paper build block lists/effective protection are not confirmed"], "error": None}


def configure_anti_xray(options, paths):
    options = effective_anticheat_config(options)
    if str(options.get("server_type", "PAPER")).upper() not in {"PAPER", "PURPUR"}:
        return anti_xray_status(options, paths)
    ownership_path = paths["state"] / "anti-xray-managed.json"
    ownership = safe_read_json(ownership_path, {})
    owned = ownership.setdefault("files", {})
    requested = options["security_enabled"] and bool_option(options, "anti_xray_enabled", True)
    legacy = read_state(paths).get("security", {}).get("anti_xray", {})
    legacy_files = legacy.get("config_files", []) if legacy.get("requested") else []
    changed = False
    targets = {str(p.relative_to(paths["data"])): (p, d) for p, d in paper_world_targets(options, paths)}
    # Restore previously managed worlds too, even after a world/management switch.
    for relative in set(owned) | set(legacy_files):
        path = paths["data"] / relative
        # Recorded ownership may outlive the active world. Never follow a record
        # outside the data root when recovering an older ownership list.
        if not path.resolve().is_relative_to(paths["data"].resolve()):
            raise ValueError("Managed Anti-Xray path leaves data root")
        targets.setdefault(relative, (path, "old"))
    for relative, (path, dimension) in targets.items():
        manage = requested and dimension != "old"
        if dimension == "default":
            manage = manage and bool_option(options, "anti_xray_manage_defaults", True)
        if dimension == "nether":
            manage = manage and bool_option(options, "anti_xray_manage_nether", True)
        data = safe_load_yaml(path)
        anti = data.setdefault("anticheat", {}).setdefault("anti-xray", {})
        before = copy.deepcopy(anti)
        record = owned.get(relative, {})
        if not manage:
            if not record and relative in legacy_files and anti.get("enabled") is True:
                anti["enabled"] = False
            for key, previous in record.get("before", {}).items():
                if anti.get(key) == record.get("after", {}).get(key):
                    if previous["exists"]:
                        anti[key] = previous["value"]
                    else:
                        anti.pop(key, None)
            owned.pop(relative, None)
        else:
            values = {"enabled": dimension != "end" or bool_option(options, "anti_xray_manage_end", False),
                      "engine-mode": options["anti_xray_engine_mode"], "update-radius": 2}
            original = record.get("before", {})
            for key, value in values.items():
                if key not in original:
                    original[key] = {"exists": key in anti, "value": anti.get(key)}
                anti[key] = value
            owned[relative] = {"before": original, "after": values}
        if anti != before:
            backup_file(path, paths["backups"])
            atomic_write_text(path, dump_yaml(data))
            changed = True
    ownership["restart_required"] = changed or bool(ownership.get("restart_required"))
    if options.get("_controlled_start"):
        ownership["restart_required"] = False
    atomic_write_json(ownership_path, ownership)
    result = anti_xray_status(options, paths)
    result["restart_required"] = ownership["restart_required"]
    return result


def jar_plugin_name(path):
    try:
        return plugin_service.descriptor(path.read_bytes())["name"]
    except (OSError, ValueError, zipfile.BadZipFile, yaml.YAMLError):
        return ""


def is_grim_jar(path):
    if not path.is_file() or path.stat().st_size < MIN_GRIM_JAR_BYTES:
        return False
    plugin_name = jar_plugin_name(path).lower()
    return plugin_name == "grimac"


def find_grim_jars(directory):
    if not directory.is_dir():
        return []
    candidates = []
    for path in sorted(directory.glob("*.jar"), key=lambda item: item.name.lower()):
        if plugin_service.identity(path) == "grimac":
            candidates.append(path)
    return candidates


def grim_initial_config(content, options):
    """Use this exact build's defaults only; never replace a user's punishments.

    Template: legacy root ``punishments.yml``, else Grim 2.3.74 ``punishments/en.yml``.
    Only ``[setback]`` and ``[log]`` template commands are kept. The addon's own
    private ``[alert]`` line (the only source of the log lines the event evaluation
    parses) replaces the template alert; kick/ban/console/[webhook]/[proxy] never pass.
    """
    with zipfile.ZipFile(io.BytesIO(content)) as jar:
        names = set(jar.namelist())
        template = next((name for name in ("punishments.yml", "punishments/en.yml") if name in names), None)
        if template is None:
            return {}
        if jar.getinfo(template).file_size > MAX_YAML_BYTES:
            raise ValueError("Grim punishment template too large")
        document = yaml.safe_load(jar.read(template))
    if not isinstance(document, dict) or not isinstance(document.get("Punishments"), dict):
        raise ValueError("Invalid Grim punishment template")
    policy = effective_anticheat_config(options)
    for category in document["Punishments"].values():
        if not isinstance(category, dict):
            raise ValueError("Invalid Grim punishment template")
        category["remove-violations-after"] = 300
        commands = []
        template_commands = category.get("commands") or []
        if not isinstance(template_commands, list):
            raise ValueError("Invalid Grim punishment template")
        for command in template_commands:
            match = re.fullmatch(r"\s*(\d+:\d+)\s+(\[setback\]|\[log\])\s*", str(command))
            if match:
                commands.append(f"{match.group(1)} {match.group(2)}")
        commands.append(f"{policy['grim_public_alert_threshold']}:{policy['grim_public_alert_interval']} [alert]")
        category["commands"] = commands
    return {"punishments.yml": dump_yaml(document)}


def validate_downloaded_grim(path, expected_sha512=""):
    # The catalog digest is mandatory; structural JAR checks alone prove no integrity.
    if not re.fullmatch(r"[0-9a-fA-F]{128}", str(expected_sha512 or "")):
        raise RuntimeError("missing or invalid SHA-512 for Grim download; refusing installation")
    digest = hashlib.sha512()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected_sha512.lower():
        raise RuntimeError("SHA-512 mismatch for Grim download; refusing installation")
    if not path.is_file() or path.stat().st_size < MIN_GRIM_JAR_BYTES:
        raise RuntimeError("downloaded Grim jar is too small")
    if not zipfile.is_zipfile(path):
        raise RuntimeError("downloaded Grim file is not a valid jar")
    plugin_name = jar_plugin_name(path).lower()
    if plugin_name != "grimac":
        raise RuntimeError("downloaded jar does not identify as Grim")


def active_server_label(options, data_dir=None):
    if world_manager is not None:
        try:
            resolved = world_manager.resolve(options, data_dir or Path("/media/minecraft-java"))
            return resolved.get("display_name") or resolved.get("folder") or "minecraft"
        except Exception:
            pass
    return option_text(options, "server_name", "") or option_text(options, "level_name", "minecraft")


def replace_grim_server_name_keys(value, server_name):
    changed = False
    if isinstance(value, dict):
        updated = {}
        for key, child in value.items():
            if str(key) in {"serverName", "server-name", "server_name"} and child != server_name:
                updated[key] = server_name
                changed = True
            else:
                new_child, child_changed = replace_grim_server_name_keys(child, server_name)
                updated[key] = new_child
                changed = changed or child_changed
        return updated, changed
    if isinstance(value, list):
        updated_items = []
        for item in value:
            new_item, item_changed = replace_grim_server_name_keys(item, server_name)
            updated_items.append(new_item)
            changed = changed or item_changed
        return updated_items, changed
    return value, False


def configure_grim_datastore_server_name(options, paths):
    grim_dir = paths["plugins"] / "GrimAC"
    server_name = active_server_label(options, paths["data"])
    if not server_name or not grim_dir.is_dir() or yaml is None:
        return {"changed": False, "server_name": server_name, "files": []}
    changed_files = []
    for config in sorted(list(grim_dir.rglob("*.yml")) + list(grim_dir.rglob("*.yaml")), key=lambda item: str(item).lower()):
        if config.name.lower() == "punishments.yml" or config.stat().st_size > MAX_YAML_BYTES:
            continue
        try:
            data = safe_load_yaml(config)
            updated, changed = replace_grim_server_name_keys(data, server_name)
            if not changed:
                continue
            backup_file(config, paths["backups"], keep=5)
            text = dump_yaml(updated)
            yaml.safe_load(text)
            atomic_write_text(config, text)
            changed_files.append(str(config.relative_to(paths["data"])))
        except Exception:
            continue
    return {"changed": bool(changed_files), "server_name": server_name, "files": changed_files}


def modrinth_grim_versions(timeout=20):
    query = "?loaders=%5B%22bukkit%22,%22paper%22,%22purpur%22,%22spigot%22,%22folia%22%5D"
    req = urllib.request.Request(MODRINTH_GRIM_VERSIONS + query, headers={"User-Agent": "ha-minecraft-addon/1"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"Modrinth returned HTTP {response.status}")
        data = json.loads(response.read().decode("utf-8"))
    return data if isinstance(data, list) else []


def version_key(value):
    pieces = re.split(r"[^0-9A-Za-z]+", str(value or ""))
    key = []
    for piece in pieces:
        if not piece:
            continue
        key.append((0, int(piece)) if piece.isdigit() else (1, piece.lower()))
    return key


def version_newer(left, right):
    return version_key(left) > version_key(right)


def select_modrinth_file(version):
    files = version.get("files") or []
    return next((item for item in files if item.get("primary")), None) or (files[0] if files else None)


def version_payload(version):
    primary = select_modrinth_file(version)
    if not primary or not primary.get("url"):
        return None
    version_type = str(version.get("version_type") or "release")
    return {
        "version": str(version.get("version_number") or ""),
        "url": primary["url"],
        "sha512": (primary.get("hashes") or {}).get("sha512", ""),
        "source": "modrinth",
        "channel": "stable" if version_type == "release" else "beta_or_snapshot",
        "version_type": version_type,
        "game_versions": version.get("game_versions") or [],
        "loaders": version.get("loaders") or [],
    }


def server_minecraft_version(options, paths):
    configured = option_text(options, "minecraft_version", "")
    if configured and configured.upper() != "LATEST":
        return configured
    # Last trusted startup wins, irrespective of which server software logged it.
    for line in reversed(read_latest_log(paths).splitlines()):
        body = trusted_server_log_body(line)
        if body is None:
            continue
        match = re.match(r"(?:Loading Purpur .+ for Minecraft |Starting minecraft server version )"
                         r"([0-9][0-9A-Za-z_.-]*)", body, re.IGNORECASE)
        if match:
            return match.group(1)
    return ""


def latest_modrinth_grim_info(game_version="", timeout=20):
    versions = modrinth_grim_versions(timeout)
    payloads = [payload for payload in (version_payload(version) for version in versions) if payload]
    if not payloads:
        raise RuntimeError("no Grim releases found on Modrinth")
    considered = [payload for payload in payloads if game_version in payload.get("game_versions", [])] if game_version else payloads
    stable = max((payload for payload in considered if payload["version_type"] == "release"),
                 key=lambda item: version_key(item["version"]), default=None)
    available = max(considered, key=lambda item: version_key(item["version"]), default=None)
    return {
        "stable": stable,
        "available": available,
        "all": payloads,
        "game_version": game_version,
        "game_version_matched": bool(game_version and considered),
    }


def latest_modrinth_grim(timeout=20):
    info = latest_modrinth_grim_info(timeout=timeout)
    if info["stable"]:
        return info["stable"]
    raise RuntimeError("no stable Grim release found on Modrinth")


def download_file(url, target, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "ha-minecraft-addon/1"})
    target.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"download returned HTTP {response.status}")
        tmp = target
        with tmp.open("wb") as handle:
            shutil.copyfileobj(response, handle)


def read_latest_log(paths, max_bytes=750_000):
    path = paths["data"] / "logs" / "latest.log"
    if not path.is_file():
        return ""
    try:
        with path.open("rb") as handle:
            if path.stat().st_size > max_bytes:
                handle.seek(-max_bytes, os.SEEK_END)
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def trusted_server_log_body(line):
    """Accept known server/plugin log envelopes, never a chat thread or nested prefix."""
    match = re.fullmatch(
        r"\[\d{2}:\d{2}:\d{2}(?: (?:INFO|WARN|ERROR)\]|\] "
        r"\[(?:Server thread|ServerMain|GrimAC|HAMinecraftBridge)/(?:INFO|WARN|ERROR)\]):\s*(?P<body>[^\r\n]*)",
        str(line).rstrip("\r\n"),
    )
    return match.group("body") if match else None


def grim_runtime_log_body(line):
    body = trusted_server_log_body(line)
    if body is None:
        return None
    if body.startswith("[GrimAC] "):
        return body[len("[GrimAC] "):]
    if re.match(r"(?:Loading server plugin GrimAC\b|Enabling GrimAC\b|Grim Version:|New GrimAC version found!)", body):
        return body
    return None


def parse_grim_update_from_log(text):
    for line in reversed(text.splitlines()):
        body = grim_runtime_log_body(line)
        if body is None:
            continue
        match = re.match(r"New GrimAC version found!\s+Version\s+([A-Za-z0-9_.+-]+)\s+is available", body)
        if match:
            version = match.group(1)
            return {"version": version, "channel": "beta_or_snapshot" if "-" in version else "stable", "source": "grim_log"}
    return None


def parse_grim_runtime_status(paths):
    text = read_latest_log(paths)
    status = {
        "plugin_discovered": False,
        "loaded": None,
        "enabled": None,
        "packet_manager_active": None,
        "commands_registered": None,
        "healthy": None,
        "runtime_compatible": None,
        "runtime_detection": "unknown",
        "detected_server_version_by_grim": None,
        "runtime_error": None,
        "runtime_reason": None,
        "runtime_warnings": [],
        "grim_reported_update": parse_grim_update_from_log(text),
        "runtime_version": None,
    }
    if not text:
        return status
    grim_lines = [body for line in text.splitlines() if (body := grim_runtime_log_body(line)) is not None]
    if not grim_lines:
        return status
    joined = "\n".join(grim_lines)
    status["plugin_discovered"] = bool(re.search(r"(GrimAC \(|Loading server plugin GrimAC|Enabling GrimAC)", joined))
    if re.search(r"Loading server plugin GrimAC", joined):
        status["loaded"] = True
    if re.search(r"Enabling GrimAC", joined):
        status["enabled"] = True
    if re.search(r"Registering packets", joined):
        status["packet_manager_active"] = None
    if re.search(r"Registering tick schedulers", joined):
        status["packet_manager_active"] = True
    if re.search(r"Successfully registered internal expansion: grim", joined, re.IGNORECASE):
        status["commands_registered"] = None
    version_match = re.search(r"(?:Loading server plugin GrimAC v|Enabling GrimAC v|Grim Version:\s*)([A-Za-z0-9_.+-]+)", joined)
    if version_match:
        status["runtime_version"] = version_match.group(1)
    critical_hits = []
    for key, pattern in CRITICAL_GRIM_PATTERNS.items():
        if re.search(pattern, joined, re.IGNORECASE):
            critical_hits.append(key)
    if "packet_events_load" in critical_hits:
        status["loaded"] = False
    if "packet_manager" in critical_hits or "packet_registration" in critical_hits:
        status["packet_manager_active"] = False
        status["enabled"] = False
    if "commands" in critical_hits:
        status["commands_registered"] = False
    if "server_version_fallback" in critical_hits:
        status["runtime_detection"] = "failed"
        status["detected_server_version_by_grim"] = "V_1_8_8 fallback"
        status["runtime_compatible"] = False
    found_match = re.search(r"Your server software is preventing us from checking the Minecraft Server version\.\s+This is what we found:\s+([^.]+(?:\.[^.\s]+)*)", joined)
    if found_match:
        status["server_version_seen_by_grim"] = found_match.group(1)
    if critical_hits:
        status["healthy"] = False
        status["runtime_compatible"] = False
        if status["runtime_detection"] == "unknown":
            status["runtime_detection"] = "failed"
        if "packet_events_load" in critical_hits or "packet_manager" in critical_hits:
            status["runtime_error"] = "PacketEvents could not start on this server version"
        elif "commands" in critical_hits:
            status["runtime_error"] = "Grim commands could not be registered"
        else:
            status["runtime_error"] = "Grim runtime check failed"
        if (("packet_manager" in critical_hits or "commands" in critical_hits)
                and re.search(GRIM_SERVER_TOO_NEW_PATTERN, text)):
            status["runtime_detection"] = "server_too_new"
            status["runtime_reason"] = "server_version_too_new"
            status["runtime_error"] = GRIM_SERVER_TOO_NEW_TEXT
        status["runtime_warnings"] = [line[-300:] for line in grim_lines if any(re.search(pattern, line, re.IGNORECASE) for pattern in CRITICAL_GRIM_PATTERNS.values())]
    elif (status["plugin_discovered"] and status["loaded"] and status["enabled"]
          and status["packet_manager_active"] is True):
        status["healthy"] = status["commands_registered"] is not False
        status["runtime_compatible"] = True
        status["runtime_detection"] = "ok"
    return status


@security_locked(1)
def prepare_grim(options, paths):
    options = effective_anticheat_config(options)
    requested = bool_option(options, "security_enabled", True) and bool_option(options, "grim_enabled", True)
    auto_update = bool_option(options, "grim_auto_update", True)
    auto_compatible_beta = bool_option(options, "grim_auto_compatible_beta", True)
    update_channel = option_text(options, "grim_update_channel", "stable")
    if update_channel not in {"stable", "beta"}:
        update_channel = "stable"
    plugins = paths["plugins"]
    plugins.mkdir(parents=True, exist_ok=True)
    paths["disabled_plugins"].mkdir(parents=True, exist_ok=True)
    warnings = []
    error = None
    active = plugins / GRIM_ACTIVE
    latest_info = None
    latest = None
    latest_available = None
    source = None
    changed = False
    jar_installed = False
    if requested and str(options.get("server_type") or "PAPER").upper() == "VANILLA":
        requested = False
        warnings.append("Grim requires Paper or Purpur; Vanilla cannot load Grim")
    if options.get("_controlled_start"):
        plugin_service.apply_pending(paths["data"], controlled_start=True)
    record = plugin_service.status(paths["data"], "grimac")
    if not requested:
        if find_grim_jars(plugins):
            plugin_service.disable(paths["data"], "grimac", user=False)
            changed = True
        if options.get("_controlled_start"):
            plugin_service.apply_pending(paths["data"], controlled_start=True)
        return {"requested": False, "installed": bool(find_grim_jars(plugins)),
                "enabled_on_disk": bool(find_grim_jars(plugins)), "healthy": None,
                "restart_required": changed and not options.get("_controlled_start"),
                "warnings": [], "error": None}
    if record.get("user_disabled"):
        if options.get("_grim_explicit_enable"):
            plugin_service.restore(paths["data"], "grimac", explicit=True)
        else:
            return {"requested": True, "installed": bool(find_grim_jars(plugins)),
                    "enabled_on_disk": bool(find_grim_jars(plugins)), "healthy": False,
                    "user_disabled": True, "restart_required": bool(record.get("pending")),
                    "warnings": ["Grim vom Nutzer deaktiviert"], "error": "Grim vom Nutzer deaktiviert"}
    elif not find_grim_jars(plugins) and not record.get("pending"):
        plugin_service.restore(paths["data"], "grimac", explicit=bool(options.get("_grim_explicit_enable")))
    if options.get("_controlled_start"):
        plugin_service.apply_pending(paths["data"], controlled_start=True)
    jars = find_grim_jars(plugins)
    active = jars[0] if jars else plugins / GRIM_ACTIVE
    try:
        latest_info = latest_modrinth_grim_info(server_minecraft_version(options, paths))
        latest = latest_info.get("stable")
        latest_available = latest_info.get("available")
        if update_channel == "beta" and latest_available:
            latest = latest_available
        elif auto_compatible_beta and latest_info.get("game_version_matched") and latest_available and latest_available.get("channel") == "beta_or_snapshot":
            latest = latest_available
            warnings.append("Using compatible Grim beta/snapshot for this Minecraft version")
        if not latest_info.get("game_version_matched"):
            # An unknown target cannot establish compatibility either.
            latest = None
        if latest is None:
            error = f"No compatible Grim build allowed for Minecraft {latest_info.get('game_version') or 'unknown (LATEST)'}"
            warnings.append(error)
        source = latest["source"] if latest else None
    except Exception as exc:
        warnings.append(f"Could not check latest Grim release: {exc}")
    try:
        explicit = bool(options.get("_grim_install_requested"))
        should_download = explicit or (not active.exists() and VERIFIED_GRIM_BUILD is not None)
        if not active.exists() and not should_download and not plugin_service.status(paths["data"], "grimac").get("pending"):
            error = error or "No verified Grim build pinned; explicit installation required"
            warnings.append(error)
        if latest and should_download:
            if not explicit and (latest.get("version") != VERIFIED_GRIM_BUILD.get("version") or
                                 latest.get("sha512") != VERIFIED_GRIM_BUILD.get("sha512") or
                                 server_minecraft_version(options, paths) not in VERIFIED_GRIM_BUILD.get("minecraft_versions", [])):
                raise RuntimeError("Catalog release differs from verified Grim pin")
            tmp = plugins / GRIM_DOWNLOAD
            download_file(latest["url"], tmp)
            validate_downloaded_grim(tmp, latest.get("sha512"))
            plugin_service.stage(paths["data"], tmp.read_bytes(), latest.get("sha512"),
                                 latest["url"], managed=True, explicit=explicit or VERIFIED_GRIM_BUILD is not None, expected_id="grimac",
                                 initial_config=grim_initial_config(tmp.read_bytes(), options))
            tmp.unlink()
            changed = True
            if options.get("_controlled_start"):
                plugin_service.apply_pending(paths["data"], controlled_start=True)
                active = find_grim_jars(plugins)[0]
                jar_installed = True
    except Exception as exc:
        error = str(exc)
        warnings.append(error)
        try:
            (plugins / GRIM_DOWNLOAD).unlink()
        except OSError:
            pass
    installed = active.is_file()
    datastore_config = configure_grim_datastore_server_name(options, paths) if installed and options.get("_controlled_start") else {"changed": False, "server_name": active_server_label(options, paths["data"]), "files": []}
    if datastore_config.get("changed"):
        warnings.append(f"Updated Grim datastore serverName to {datastore_config.get('server_name')}")
        changed = True
    state_meta = read_state(paths).get("grim", {})
    installed_version = state_meta.get("installed_version") or state_meta.get("version")
    service_record = plugin_service.status(paths["data"], "grimac")
    if service_record.get("enabled"):
        installed_version = service_record.get("version") or installed_version
    if latest and jar_installed:
        installed_version = latest.get("version")
    runtime = parse_grim_runtime_status(paths)
    if not installed_version and runtime.get("runtime_version"):
        installed_version = runtime["runtime_version"]
    log_update = runtime.get("grim_reported_update")
    latest_available_version = (latest_available or {}).get("version")
    latest_available_channel = (latest_available or {}).get("channel")
    if log_update and latest_info is None:
        latest_available_version = log_update["version"]
        latest_available_channel = log_update["channel"]
        warnings.append("Using Grim update log because the release catalog is unavailable")
    update_available = bool(installed_version and latest_available_version and version_newer(latest_available_version, installed_version))
    return {
        "requested": True,
        "installed": installed,
        "enabled_on_disk": installed,
        "plugin_discovered": runtime.get("plugin_discovered"),
        "loaded": runtime.get("loaded"),
        "enabled": runtime.get("enabled"),
        "packet_manager_active": runtime.get("packet_manager_active"),
        "commands_registered": runtime.get("commands_registered"),
        "healthy": runtime.get("healthy"),
        "compatible": runtime.get("runtime_compatible"),
        "declared_compatible": None,
        "runtime_compatible": runtime.get("runtime_compatible"),
        "runtime_detection": runtime.get("runtime_detection"),
        "detected_server_version_by_grim": runtime.get("detected_server_version_by_grim"),
        "runtime_error": runtime.get("runtime_error"),
        "version": installed_version,
        "installed_version": installed_version,
        "latest_version": (latest or {}).get("version") if latest else None,
        "latest_stable_version": (latest_info.get("stable") or {}).get("version") if latest_info else None,
        "latest_available_version": latest_available_version,
        "latest_available_channel": latest_available_channel,
        "latest_available_source": "modrinth" if latest_info is not None else ("grim_log" if log_update else None),
        "download_source": source,
        "update_available": update_available,
        "auto_update": auto_update,
        "auto_compatible_beta": auto_compatible_beta,
        "datastore_server_name": datastore_config.get("server_name"),
        "datastore_config_files": datastore_config.get("files", []),
        "update_channel": update_channel,
        "restart_required": bool((changed or service_record.get("pending")) and not options.get("_controlled_start")),
        "warnings": warnings + runtime.get("runtime_warnings", []),
        "error": runtime.get("runtime_error") or error,
    }


def read_state(paths):
    try:
        data = json.loads(paths["state_file"].read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(paths, payload):
    payload["updated_at"] = iso_now()
    atomic_write_json(paths["state_file"], payload)


def file_revision(path):
    if not path.is_file():
        return {"exists": False, "mtime": None, "size": 0, "sha256": None}
    stat = path.stat()
    return {"exists": True, "mtime": stat.st_mtime, "size": stat.st_size, "sha256": sha256_file(path)}


def validate_punishments_document(data):
    warnings = []
    errors = []
    if not isinstance(data, dict):
        errors.append("YAML root must be a mapping")
        return {"valid": False, "warnings": warnings, "errors": errors}
    punishments = data.get("Punishments")
    if punishments is None:
        warnings.append("Missing Punishments section")
    elif not isinstance(punishments, dict):
        errors.append("Punishments must be a mapping")
    else:
        for category, payload in punishments.items():
            if not isinstance(payload, dict):
                errors.append(f"{category}: category must be a mapping")
                continue
            commands = payload.get("commands", [])
            if commands is None:
                commands = []
            if not isinstance(commands, list):
                errors.append(f"{category}: commands must be a list")
                continue
            for command in commands:
                if not isinstance(command, str) or not re.match(r"^\d+:\d+\s+\S+", command):
                    warnings.append(f"{category}: custom or unknown command syntax: {command}")
    return {"valid": not errors, "warnings": warnings, "errors": errors}


def load_punishments(paths):
    path = paths["punishments"]
    raw = path.read_text(encoding="utf-8") if path.is_file() else ""
    data = safe_load_yaml(path) if path.is_file() else {"Punishments": {}}
    validation = validate_punishments_document(data)
    punishments = data.get("Punishments") if isinstance(data, dict) else {}
    categories = []
    if isinstance(punishments, dict):
        for name, payload in punishments.items():
            payload = payload if isinstance(payload, dict) else {}
            categories.append(
                {
                    "name": str(name),
                    "remove_violations_after": payload.get("remove-violations-after"),
                    "checks": payload.get("checks") if isinstance(payload.get("checks"), list) else [],
                    "commands": payload.get("commands") if isinstance(payload.get("commands"), list) else [],
                }
            )
    return {
        "path": str(path),
        "raw": raw,
        "revision": file_revision(path),
        "valid": validation["valid"],
        "warnings": validation["warnings"],
        "errors": validation["errors"],
        "categories": categories,
    }


@security_locked(0)
def save_punishments(paths, raw_text, expected_sha=None, force=False):
    path = paths["punishments"]
    if len(raw_text.encode("utf-8")) > MAX_YAML_BYTES:
        raise RuntimeError("punishments.yml is too large")
    current = file_revision(path)
    if expected_sha and current["sha256"] != expected_sha and not force:
        raise RuntimeError("punishments.yml changed outside the Ingress editor")
    data = yaml.safe_load(raw_text) if yaml else None
    validation = validate_punishments_document(data)
    if not validation["valid"]:
        raise RuntimeError("; ".join(validation["errors"]))
    if path.is_file():
        backup_file(path, paths["backups"])
    atomic_write_text(path, raw_text)
    append_event(paths, {"action": "punishments_saved", "source": "ingress", "raw": None})
    return load_punishments(paths)


@security_locked(0)
def append_event(paths, event):
    if getattr(_security_lock_local, "suppress_events", False):
        return
    paths["state"].mkdir(parents=True, exist_ok=True)
    payload = {
        "id": str(event.get("id") or uuid.uuid4()),
        "timestamp": event.get("timestamp") or iso_now(),
        "player": event.get("player"),
        "check": event.get("check"),
        "category": event.get("category"),
        "violation_level": event.get("violation_level"),
        "uuid": event.get("uuid"),
        "details": event.get("details") if isinstance(event.get("details"), dict) else {},
        "source_type": event.get("source_type"),
        "score_delta": event.get("score_delta"),
        "security_score_current": event.get("security_score_current"),
        "severity": event.get("severity"),
        "confidence": event.get("confidence"),
        "status": event.get("status") or "open",
        "verbose": event.get("verbose"),
        "action": event.get("action"),
        "source": event.get("source") or "addon",
        "raw": event.get("raw"),
    }
    with paths["events"].open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


XRAY_BLOCK_WEIGHTS = {
    "minecraft:diamond_ore": 4,
    "minecraft:deepslate_diamond_ore": 5,
    "minecraft:ancient_debris": 10,
    "minecraft:emerald_ore": 4,
    "minecraft:deepslate_emerald_ore": 5,
    "minecraft:gold_ore": 1,
    "minecraft:deepslate_gold_ore": 1,
    "minecraft:nether_gold_ore": 0,
}


DEFAULT_XRAY_RULES = {
    "window_minutes": 20,
    "alert_threshold": 120,
    "alert_cooldown_seconds": 300,
    "series_bonus": [
        {"hits": 12, "bonus": 10},
        {"hits": 20, "bonus": 25},
        {"hits": 30, "bonus": 50},
    ],
    "blocks": {
        block: {"enabled": weight > 0, "weight": weight}
        for block, weight in XRAY_BLOCK_WEIGHTS.items()
    },
}


DEFAULT_GRIM_RULES = {
    "weights": {
        "low": {"base": 2, "vl_factor": 0.25},
        "medium": {"base": 5, "vl_factor": 0.45},
        "high": {"base": 10, "vl_factor": 0.75},
    },
    "checks": {
        "GroundSpoof": "low",
        "MinorMovement": "low",
        "TickTimer": "medium",
        "Timer": "medium",
        "BadPackets": "medium",
        "Reach": "high",
        "KillAura": "high",
        "Fly": "high",
        "Flight": "high",
        "Speed": "high",
    },
    "repeat_bonus": {"events": 3, "bonus": 2},
    "trust_factors": {
        "default": 1.0,
        "version_mismatch": 0.75,
        "via": 0.65,
        "bedrock": 0.50,
    },
}


DEFAULT_AUTOKICK_CONFIG = {
    "security_autokick": {
        "enabled": False,
        "combination_window_seconds": 30,
        "combination_settle_seconds": 5,
        "default_cooldown_seconds": 300,
        "rules": {},
    }
}

DEFAULT_COMBINATION_RULE = {
    "enabled": True,
    "autokick": False,
    "match_mode": "exact",
    "minimum_confidence": "high",
    "block_on_false_positive_context": True,
    "rcon_alert_target": "off",
    "rcon_alert_players": [],
    "cooldown_seconds": 300,
}

CHECK_ALIASES = {
    "killaura": "KillAura",
    "hitbox": "Hitboxes",
    "hitboxes": "Hitboxes",
    "badaura": "KillAura",
    "groundspoof": "GroundSpoof",
    "ticktimer": "TickTimer",
    "timer": "Timer",
    "simulation": "Simulation",
    "badpackets": "BadPackets",
    "reach": "Reach",
    "aim": "Aim",
    "fly": "Fly",
    "flight": "Fly",
    "speed": "Speed",
}

CONFIDENCE_ORDER = {"low": 1, "medium": 2, "high": 3}


def safe_player(value):
    text = str(value or "").strip()
    return text if re.fullmatch(r"[A-Za-z0-9_.]{1,32}", text) else ""


def normalized_block(value):
    block = str(value or "").strip().lower()
    if not block:
        return ""
    if ":" not in block:
        block = f"minecraft:{block}"
    return block if re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", block) else ""


def read_xray_state(paths):
    try:
        data = json.loads(paths["xray_state"].read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def write_xray_state(paths, state):
    atomic_write_json(paths["xray_state"], state)


def read_grim_state(paths):
    try:
        data = json.loads(paths["grim_state"].read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def write_grim_state(paths, state):
    atomic_write_json(paths["grim_state"], state)


def safe_read_json(path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else copy.deepcopy(default)
    except (OSError, json.JSONDecodeError):
        return copy.deepcopy(default)


def normalize_check_name(name):
    text = re.sub(r"[^A-Za-z0-9_.-]", "", str(name or "").strip())
    if not text:
        return ""
    lowered = text.lower()
    return CHECK_ALIASES.get(lowered, text[:1].upper() + text[1:])


def build_combination_key(check_names):
    normalized = {normalize_check_name(name) for name in check_names}
    normalized.discard("")
    return "|".join(sorted(normalized))


def combination_label(key):
    return " + ".join(part for part in str(key or "").split("|") if part)


def sanitize_autokick_rule(payload, default_cooldown=300):
    source = payload if isinstance(payload, dict) else {}
    target = str(source.get("rcon_alert_target") or DEFAULT_COMBINATION_RULE["rcon_alert_target"])
    if target not in {"off", "all", "ops", "named_players"}:
        target = "off"
    mode = str(source.get("match_mode") or DEFAULT_COMBINATION_RULE["match_mode"])
    if mode not in {"exact", "contains"}:
        mode = "exact"
    confidence = str(source.get("minimum_confidence") or DEFAULT_COMBINATION_RULE["minimum_confidence"])
    if confidence not in CONFIDENCE_ORDER:
        confidence = "high"
    players = source.get("rcon_alert_players") or []
    if isinstance(players, str):
        players = [part.strip() for part in players.split(",")]
    players = [safe_player(item) for item in players if safe_player(item)]
    return {
        "enabled": bool(source.get("enabled", DEFAULT_COMBINATION_RULE["enabled"])),
        "autokick": bool(source.get("autokick", DEFAULT_COMBINATION_RULE["autokick"])),
        "match_mode": mode,
        "minimum_confidence": confidence,
        "block_on_false_positive_context": bool(source.get("block_on_false_positive_context", DEFAULT_COMBINATION_RULE["block_on_false_positive_context"])),
        "rcon_alert_target": target,
        "rcon_alert_players": players,
        "cooldown_seconds": max(0, min(86400, int(source.get("cooldown_seconds") or default_cooldown or 300))),
        "last_action": source.get("last_action") if isinstance(source.get("last_action"), dict) else {},
    }


def read_autokick_config(paths):
    try:
        data = json.loads(paths["autokick_config"].read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = copy.deepcopy(DEFAULT_AUTOKICK_CONFIG)
    except (OSError, json.JSONDecodeError) as exc:
        append_event(paths, {"check": "Autokick", "category": "Admin", "action": "autokick_disabled_config_error", "source": "addon", "source_type": "admin", "severity": "high", "verbose": f"Autokick wurde aus Sicherheitsgruenden deaktiviert. Grund: {exc}"})
        data = copy.deepcopy(DEFAULT_AUTOKICK_CONFIG)
    root = data.get("security_autokick") if isinstance(data, dict) else {}
    root = root if isinstance(root, dict) else {}
    migrated = {
        "enabled": bool(root.get("enabled", False)),
        "combination_window_seconds": max(5, min(300, int(root.get("combination_window_seconds") or 30))),
        "combination_settle_seconds": max(1, min(60, int(root.get("combination_settle_seconds") or 5))),
        "default_cooldown_seconds": max(0, min(86400, int(root.get("default_cooldown_seconds") or 300))),
        "rules": {},
        "cooldowns": root.get("cooldowns") if isinstance(root.get("cooldowns"), dict) else {},
        "player_cooldowns": root.get("player_cooldowns") if isinstance(root.get("player_cooldowns"), dict) else {},
    }
    for key, rule in (root.get("rules") or {}).items():
        combo_key = build_combination_key(str(key).split("|"))
        if combo_key:
            migrated["rules"][combo_key] = sanitize_autokick_rule(rule, migrated["default_cooldown_seconds"])
    return {"security_autokick": migrated}


def write_autokick_config(paths, config):
    atomic_write_json(paths["autokick_config"], config)


def read_combination_stats(paths):
    return safe_read_json(paths["combination_stats"], {})


def write_combination_stats(paths, stats):
    atomic_write_json(paths["combination_stats"], stats)


@security_locked(0)
def ensure_combination_rule(paths, key):
    config = read_autokick_config(paths)
    root = config["security_autokick"]
    if key and key not in root["rules"]:
        root["rules"][key] = sanitize_autokick_rule({}, root["default_cooldown_seconds"])
        write_autokick_config(paths, config)
    return root["rules"].get(key)


def player_uuid_by_name(paths):
    result = {}
    try:
        data = json.loads((paths["data"] / "usercache.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return result
    if not isinstance(data, list):
        return result
    for entry in data:
        if not isinstance(entry, dict):
            continue
        name = safe_player(entry.get("name"))
        uuid_value = str(entry.get("uuid") or "").strip().lower()
        if name and uuid_value:
            result[name.lower()] = uuid_value
    return result


def player_key_for_event(paths, player):
    uuid_value = player_uuid_by_name(paths).get(str(player or "").lower(), "")
    return uuid_value or safe_player(player)


def xray_rule_blocks(rules):
    blocks = rules.get("blocks") if isinstance(rules, dict) else {}
    return blocks if isinstance(blocks, dict) else {}


def tracked_xray_blocks(rules):
    return {
        normalized_block(block): payload
        for block, payload in xray_rule_blocks(rules).items()
        if normalized_block(block) and isinstance(payload, dict) and bool(payload.get("enabled", True)) and int(payload.get("weight") or 0) > 0
    }


def sanitize_xray_rules(payload, options=None):
    options = options or {}
    defaults = copy.deepcopy(DEFAULT_XRAY_RULES)
    source = payload if isinstance(payload, dict) else {}
    defaults["window_minutes"] = int_option(source or options, "window_minutes", int_option(options, "xray_suspicion_window_minutes", 20, 5, 240), 5, 240)
    defaults["alert_threshold"] = int_option(source or options, "alert_threshold", int_option(options, "xray_suspicion_alert_threshold", 120, 10, 500), 10, 500)
    defaults["alert_cooldown_seconds"] = int_option(source or options, "alert_cooldown_seconds", int_option(options, "xray_suspicion_alert_cooldown_seconds", 300, 30, 3600), 30, 3600)
    blocks = source.get("blocks") if isinstance(source.get("blocks"), dict) else {}
    for block in list(DEFAULT_XRAY_RULES["blocks"]):
        incoming = blocks.get(block) if isinstance(blocks.get(block), dict) else {}
        defaults["blocks"][block] = {
            "enabled": bool(incoming.get("enabled", defaults["blocks"][block]["enabled"])),
            "weight": max(0, min(50, int(incoming.get("weight", defaults["blocks"][block]["weight"]) or 0))),
        }
    return defaults


def load_xray_rules(paths, options=None):
    try:
        data = json.loads(paths["xray_rules"].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    return sanitize_xray_rules(data, options or {})


@security_locked(0)
def save_xray_rules(paths, payload, options=None):
    rules = sanitize_xray_rules(payload, options or {})
    atomic_write_json(paths["xray_rules"], rules)
    return rules


def xray_weight(block, visible=False, rules=None):
    rules = rules or DEFAULT_XRAY_RULES
    entry = tracked_xray_blocks(rules).get(normalized_block(block))
    if not entry:
        return 0
    base = int(entry.get("weight") or 0)
    if base <= 0:
        return 0
    if visible is None:
        return base
    return max(1, base // 2) if visible else base


def score_xray_observations(observations, rules, now_epoch=None, world=None):
    now_epoch = float(now_epoch or time.time())
    window_seconds = int(rules.get("window_minutes") or 20) * 60
    tracked = tracked_xray_blocks(rules)
    kept = [
        item
        for item in observations
        if (
            isinstance(item, dict)
            and normalized_block(item.get("block")) in tracked
            and xray_weight(item.get("block"), item.get("visible"), rules) > 0
            and now_epoch - float(item.get("timestamp_epoch", 0)) <= window_seconds
            and (not world or not item.get("world") or item.get("world") == world)
        )
    ]
    ore_hits = len(kept)
    hidden_hits = sum(1 for item in kept if item.get("visible") is False)
    unknown_visibility_hits = sum(1 for item in kept if item.get("visible") is None)
    score = sum(xray_weight(item.get("block"), item.get("visible"), rules) for item in kept)
    for bonus in rules.get("series_bonus") or []:
        if isinstance(bonus, dict) and ore_hits >= int(bonus.get("hits") or 0):
            score += int(bonus.get("bonus") or 0)
    return {
        "observations": kept[-200:],
        "score": score,
        "hidden_hits": hidden_hits,
        "unknown_visibility_hits": unknown_visibility_hits,
        "ore_hits": ore_hits,
    }


def build_xray_alert_command(player, score, block):
    safe_name = safe_player(player) or "unbekannter Spieler"
    safe_block = normalized_block(block).replace("minecraft:", "") or "unbekannter Fund"
    return f"say [Security] Cheatverdacht: {safe_name} hat Xray-Score {int(score)} erreicht ({safe_block}). Bitte pruefen."


def severity_for_score(score):
    score = int(score or 0)
    if score >= 80:
        return "high"
    if score >= 30:
        return "medium"
    return "low"


def grim_check_category(check):
    check_text = str(check or "").strip()
    checks = DEFAULT_GRIM_RULES["checks"]
    if check_text in checks:
        return checks[check_text]
    lowered = check_text.lower()
    if any(token in lowered for token in ("killaura", "reach", "speed", "fly", "flight")):
        return "high"
    if any(token in lowered for token in ("timer", "badpacket", "packet", "simulation")):
        return "medium"
    return "low"


def parse_grim_details(text):
    details = {}
    raw = str(text or "")
    for key, value in re.findall(r"\b([A-Za-z][A-Za-z0-9_.-]*)=([^,\s]+)", raw):
        details[key] = value.rstrip(".,;")
    for key, value in re.findall(r"\b(claimed|type|packets|offset|ping)\s+([^,\s]+)", raw, re.IGNORECASE):
        details.setdefault(key, value.rstrip(".,;"))
    offset_match = re.search(r"(?:^|\s)([+-]?(?:\d+\.\d+|\.\d+))(?:\s|$)", raw)
    if offset_match:
        details.setdefault("offset", offset_match.group(1))
    gl_match = re.search(r"/gl\s+(\d+)", raw, re.IGNORECASE)
    if gl_match:
        details.setdefault("gl", gl_match.group(1))
    return details


def detect_context_factors(paths, options, player):
    factors = []
    factor = float(DEFAULT_GRIM_RULES["trust_factors"]["default"])
    log_text = read_latest_log(paths)
    via = via_version_status(paths)
    server_version = server_minecraft_version(options, paths)
    player_pattern = re.escape(str(player or ""))
    client_version = ""
    if player:
        match = re.search(player_pattern + r".{0,160}(?:client|version|protocol)[^0-9]*(\d+(?:\.\d+){1,2}|protocol\s*\d+)", log_text, re.IGNORECASE)
        if match:
            client_version = match.group(1)
    if via.get("detected"):
        factors.append("ViaVersion detected")
        factor = min(factor, DEFAULT_GRIM_RULES["trust_factors"]["via"])
    if str(player).startswith(".") or (bool_option(options, "bedrock_enabled", False) and re.search(r"(Geyser|Floodgate).*" + player_pattern, log_text, re.IGNORECASE)):
        factors.append("Geyser/Floodgate context")
        factor = min(factor, DEFAULT_GRIM_RULES["trust_factors"]["bedrock"])
    if client_version and server_version and client_version != server_version:
        factors.append(f"client {client_version} != server {server_version}")
        factor = min(factor, DEFAULT_GRIM_RULES["trust_factors"]["version_mismatch"])
    if not factors:
        factors.append("standard Java context")
    confidence = "high" if factor >= 0.95 else "medium" if factor >= 0.70 else "low"
    return {"factor": factor, "confidence": confidence, "factors": factors, "client_version": client_version, "server_version": server_version}


def score_grim_delta(check, vl_delta, repetition_count, context):
    category = grim_check_category(check)
    weight = DEFAULT_GRIM_RULES["weights"][category]
    delta = max(0, int(vl_delta or 0))
    if delta <= 0:
        return {"score_delta": 0, "category": category, "severity": "low"}
    score = int(round((int(weight["base"]) + delta * float(weight["vl_factor"])) * float(context.get("factor") or 1.0)))
    repeat = DEFAULT_GRIM_RULES["repeat_bonus"]
    if repetition_count >= int(repeat["events"]):
        score += int(repeat["bonus"])
    score = max(1, score)
    return {"score_delta": score, "category": category, "severity": severity_for_score(score)}


def false_positive_contexts(parsed, context):
    details = parsed.get("details") if isinstance(parsed.get("details"), dict) else {}
    check = normalize_check_name(parsed.get("check"))
    contexts = []
    if context.get("confidence") != "high":
        contexts.extend(context.get("factors") or [])
    # Only parsed trusted Grim details reach here; retain explicit context flags.
    for name in ("lag", "bedrock", "teleport", "bypass"):
        if str(details.get(name, "")).lower() in {"true", "1", "yes"}:
            contexts.append(name)
    offset_text = str(details.get("offset") or "")
    try:
        offset = abs(float(offset_text))
    except ValueError:
        offset = None
    if check == "Simulation" and offset is not None and 0.035 <= offset <= 0.055:
        contexts.append("bubble_bounce_suspected")
    return list(dict.fromkeys(contexts))


def confidence_min(items):
    confidence = "high"
    for item in items:
        value = str(item.get("confidence") or "medium")
        if CONFIDENCE_ORDER.get(value, 2) < CONFIDENCE_ORDER.get(confidence, 3):
            confidence = value
    return confidence


@security_locked(0)
def update_combination_stats(paths, key, player, confidence):
    stats = read_combination_stats(paths)
    now = iso_now()
    item = stats.setdefault(
        key,
        {
            "first_seen": now,
            "last_seen": now,
            "occurrence_count": 0,
            "players": [],
            "affected_players": 0,
            "last_player": "",
            "confidence_counts": {"low": 0, "medium": 0, "high": 0},
            "last_confidence": confidence,
            "last_kick": None,
        },
    )
    item["last_seen"] = now
    item["occurrence_count"] = int(item.get("occurrence_count") or 0) + 1
    players = set(item.get("players") if isinstance(item.get("players"), list) else [])
    players.add(player)
    item["players"] = sorted(players, key=str.lower)
    item["affected_players"] = len(players)
    item["last_player"] = player
    counts = item.setdefault("confidence_counts", {"low": 0, "medium": 0, "high": 0})
    counts[confidence] = int(counts.get(confidence) or 0) + 1
    item["last_confidence"] = confidence
    write_combination_stats(paths, stats)
    ensure_combination_rule(paths, key)
    return item


def rule_matches(rule_key, rule, observed_key):
    rule_checks = set(str(rule_key or "").split("|")) - {""}
    observed = set(str(observed_key or "").split("|")) - {""}
    if not rule_checks or not observed:
        return False
    if rule.get("match_mode") == "contains":
        return rule_checks.issubset(observed)
    return rule_checks == observed


def select_autokick_rule(config, observed_key, confidence, contexts):
    root = config.get("security_autokick") or {}
    matches = []
    for key, rule in (root.get("rules") or {}).items():
        if not rule_matches(key, rule, observed_key):
            continue
        if CONFIDENCE_ORDER.get(confidence, 0) < CONFIDENCE_ORDER.get(rule.get("minimum_confidence", "high"), 3):
            continue
        if rule.get("block_on_false_positive_context", True) and contexts:
            continue
        checks = len([part for part in str(key).split("|") if part])
        exact_priority = 0 if rule.get("match_mode") == "exact" else 1
        confidence_priority = -CONFIDENCE_ORDER.get(rule.get("minimum_confidence", "high"), 3)
        matches.append((exact_priority, -checks, confidence_priority, key, rule))
    if not matches:
        return None, None
    matches.sort(key=lambda item: item[:4])
    return matches[0][3], matches[0][4]


def player_online_for_kick(paths, options, player):
    listed = rcon_command(options, "list")
    if not listed.get("sent"):
        return False, listed
    online = {name.lower() for name in parse_rcon_list_players(listed.get("reason", ""))}
    return player.lower() in online, listed


def execute_autokick(paths, options, player, rule_key, rule, context):
    safe_name = safe_player(player)
    if not safe_name:
        return {"executed": False, "reason": "invalid_player"}
    online, list_result = player_online_for_kick(paths, options, safe_name)
    if not online:
        return {"executed": False, "reason": "player_not_online", "rcon": list_result}
    result = rcon_command(options, f"kick {safe_name} Unzulaessige Spielmanipulation erkannt. Vorgang wurde protokolliert.")
    return {"executed": bool(result.get("sent")), "reason": "executed" if result.get("sent") else "rcon_failed", "rcon": result}


@security_locked()
def evaluate_grim_sanction(paths, options, player, *, vl=None, key="", confidence="high", contexts=None):
    """Single decision path for Grim VL and combination kicks. Never bans or Xray."""
    options = effective_anticheat_config(options)
    config = read_autokick_config(paths)
    root = config["security_autokick"]
    rule_key, rule = "grim_vl", {}
    contexts = list(contexts or [])
    detected = detect_context_factors(paths, options, player)
    contexts = list(dict.fromkeys(contexts + false_positive_contexts({}, detected)))

    def decide():
        nonlocal rule_key, rule
        if "xray" in key.lower():
            return {"executed": False, "reason": "xray_not_sanctionable"}
        if not (bool_option(options, "security_enabled", True) and bool_option(options, "grim_enabled", True)
                and bool_option(options, "grim_kick_enabled", False)):
            return {"executed": False, "reason": "grim_kick_disabled"}
        if not root["enabled"]:
            return {"executed": False, "reason": "global_autokick_disabled"}
        if contexts:
            return {"executed": False, "reason": "false_positive_context"}
        if vl is not None:
            if vl < int_option(options, "grim_kick_threshold", 15, 1):
                return {"executed": False, "reason": "grim_threshold_not_reached"}
        else:
            rule_key, rule = select_autokick_rule(config, key, confidence, [])
            if not rule:
                return {"executed": False, "reason": "no_matching_rule"}
            if not rule.get("enabled", True):
                return {"executed": False, "reason": "rule_disabled"}
            if not rule.get("autokick", False):
                return {"executed": False, "reason": "rule_autokick_disabled"}
        gate = sanction_context_ready(paths, options, player)
        if not gate:
            context_reason = gate.get("reason") if isinstance(gate, dict) else None
            return {"executed": False, "reason": "context_not_confirmed",
                    "context_reason": context_reason or "context_not_confirmed"}
        if not safe_player(player):
            return {"executed": False, "reason": "invalid_player"}
        now = float(security_now())
        cooldown_seconds = max(GRIM_CONTEXT_POLICY["cooldown_seconds"],
                               int(rule.get("cooldown_seconds") or root["default_cooldown_seconds"] or 300))
        cooldown_key = f"{player.lower()}|{rule_key}"
        if vl is None and now - float(root["cooldowns"].get(cooldown_key) or 0) < cooldown_seconds:
            return {"executed": False, "reason": "rule_cooldown"}
        if now < float(root["player_cooldowns"].get(player.lower()) or 0):
            return {"executed": False, "reason": "player_cooldown"}
        # Reserve under the shared process lock before RCON, including ambiguous failures.
        root["player_cooldowns"][player.lower()] = now + cooldown_seconds
        if vl is None:
            root["cooldowns"][cooldown_key] = now
        write_autokick_config(paths, config)
        return execute_autokick(paths, options, player, rule_key, rule,
                                {"combination": key, "violation_level": vl, "contexts": contexts})

    result = decide()
    append_event(paths, {"player": player, "check": "Autokick", "category": "Security",
                        "action": "autokick_executed" if result.get("executed") else "autokick_not_executed",
                        "source": "addon", "source_type": "grim", "violation_level": vl,
                        "severity": "high" if result.get("executed") else "low", "confidence": confidence,
                        "details": {"combination": key, "rule": rule_key or "", "reason": result["reason"],
                                    "context_reason": result.get("context_reason", ""),
                                    "contexts": ", ".join(contexts)}})
    if result.get("executed") and vl is None and key:
        stats = read_combination_stats(paths)
        if key in stats:
            stats[key]["last_kick"] = iso_now()
            write_combination_stats(paths, stats)
    elif options.get("grim_public_alerts") and rule and rule.get("enabled", True) and rule.get("rcon_alert_target", "off") != "off":
        override = copy.deepcopy(options)
        override["rcon_alert_target"] = rule["rcon_alert_target"]
        override["rcon_alert_players"] = ",".join(rule.get("rcon_alert_players") or [])
        rcon_security_alert(override, f"say [Security] Grim-Kombination {combination_label(key)} bei {player}: {result['reason']}", paths, confidence)
    return result


def evaluate_grim_threshold_autokick(paths, options, player, vl, contexts=None, check=""):
    return evaluate_grim_sanction(paths, options, player, vl=vl, key=check, contexts=contexts)


def evaluate_combination_autokick(paths, options, player, key, confidence, contexts):
    return evaluate_grim_sanction(paths, options, player, key=key, confidence=confidence, contexts=contexts)


@security_locked(0)
def finalize_combination(paths, options, player_key, window):
    events = window.get("events") if isinstance(window.get("events"), list) else []
    if not events:
        return None
    player = window.get("player") or player_key
    key = build_combination_key([event.get("check") for event in events])
    if not key:
        return None
    confidence = confidence_min(events)
    contexts = []
    for event in events:
        contexts.extend(event.get("false_positive_contexts") or [])
    contexts = list(dict.fromkeys(contexts))
    stats = update_combination_stats(paths, key, player, confidence)
    decision = evaluate_combination_autokick(paths, options, player, key, confidence, contexts)
    state = read_grim_state(paths)
    player_state = (state.get("players") or {}).get(player_key)
    if isinstance(player_state, dict):
        player_state["last_combination"] = {"key": key, "label": combination_label(key), "confidence": confidence, "contexts": contexts, "decision": decision, "timestamp": iso_now()}
        write_grim_state(paths, state)
    append_event(paths, {"player": player, "check": "GrimCombination", "category": "Security", "action": "grim_combination_finalized", "source": "addon", "source_type": "grim", "severity": severity_for_score(max(int(event.get("score_delta") or 0) for event in events)), "confidence": confidence, "details": {"combination": key, "contexts": ", ".join(contexts), "decision": decision.get("reason")}, "verbose": f"Grim combination finalized: {combination_label(key)}"})
    return {"key": key, "stats": stats, "decision": decision}


@security_locked(0)
def update_combination_window(paths, options, player_key, player, event_payload, context_payload):
    state = read_grim_state(paths)
    windows = state.setdefault("combination_windows", {})
    window_seconds = read_autokick_config(paths)["security_autokick"]["combination_window_seconds"]
    now_epoch = time.time()
    current = windows.get(player_key)
    if isinstance(current, dict) and current.get("events"):
        first = float(current.get("first_epoch") or now_epoch)
        last = float(current.get("last_epoch") or first)
        if now_epoch - first > window_seconds or now_epoch < last:
            finalize_combination(paths, options, player_key, current)
            state = read_grim_state(paths)
            windows = state.setdefault("combination_windows", {})
            current = None
    event_item = {
        "check": event_payload.get("check"),
        "confidence": event_payload.get("confidence"),
        "score_delta": event_payload.get("score_delta"),
        "false_positive_contexts": context_payload.get("false_positive_contexts") or [],
    }
    if not isinstance(current, dict):
        current = {"player": player, "first_epoch": now_epoch, "last_epoch": now_epoch, "events": []}
    current["player"] = player
    current["last_epoch"] = now_epoch
    current.setdefault("events", []).append(event_item)
    windows[player_key] = current
    write_grim_state(paths, state)


@security_locked(0)
def finalize_stale_combinations(paths, options):
    state = read_grim_state(paths)
    windows = state.get("combination_windows") if isinstance(state.get("combination_windows"), dict) else {}
    if not windows:
        return 0
    settle = read_autokick_config(paths)["security_autokick"]["combination_settle_seconds"]
    now_epoch = time.time()
    finalized = 0
    for key, window in list(windows.items()):
        if not isinstance(window, dict):
            windows.pop(key, None)
            continue
        if now_epoch - float(window.get("last_epoch") or 0) >= settle:
            finalize_combination(paths, options, key, window)
            finalized += 1
            latest = read_grim_state(paths)
            latest_windows = latest.setdefault("combination_windows", {})
            latest_windows.pop(key, None)
            write_grim_state(paths, latest)
    return finalized


@security_locked(0)
def record_grim_violation(paths, options, parsed, raw_line):
    player = safe_player(parsed.get("player"))
    check = str(parsed.get("check") or "").strip()
    vl = int(parsed.get("violation_level") or 0)
    if not player or not check or vl < 0:
        return {"recorded": False, "reason": "invalid Grim event"}
    uuid_value = player_uuid_by_name(paths).get(player.lower(), "")
    key = uuid_value or player
    state = read_grim_state(paths)
    players = state.setdefault("players", {})
    player_state = players.setdefault(
        key,
        {
            "player": player,
            "uuid": uuid_value,
            "current_score": 0,
            "max_score": 0,
            "last_vl_by_check": {},
            "check_counts": {},
            "events": [],
        },
    )
    player_state["player"] = player
    if uuid_value:
        player_state["uuid"] = uuid_value
    last_vls = player_state.setdefault("last_vl_by_check", {})
    previous_vl = int(last_vls.get(check) or 0)
    vl_delta = vl if vl < previous_vl else vl - previous_vl
    last_vls[check] = vl
    counts = player_state.setdefault("check_counts", {})
    counts[check] = int(counts.get(check) or 0) + 1
    context = detect_context_factors(paths, options, player)
    fp_contexts = false_positive_contexts(parsed, context)
    scored = score_grim_delta(check, vl_delta, counts[check], context)
    current = max(0, int(player_state.get("current_score") or 0) + int(scored["score_delta"] or 0))
    player_state["current_score"] = current
    player_state["max_score"] = max(int(player_state.get("max_score") or 0), current)
    player_state["last_seen"] = parsed.get("timestamp") or iso_now()
    details = parsed.get("details") if isinstance(parsed.get("details"), dict) else {}
    summary = f"{check} x{vl}"
    if details:
        summary += " " + ", ".join(f"{key}={value}" for key, value in details.items())
    event_payload = {
        "player": player,
        "uuid": uuid_value,
        "timestamp": player_state["last_seen"],
        "check": check,
        "category": scored["category"],
        "violation_level": vl,
        "details": details,
        "source_type": "grim",
        "score_delta": scored["score_delta"],
        "security_score_current": current,
        "severity": scored["severity"],
        "confidence": context["confidence"],
        "verbose": summary,
        "action": "grim_violation",
        "source": "logparser",
        "raw": raw_line,
    }
    append_event(paths, event_payload)
    player_state["last_event"] = event_payload
    recent = player_state.setdefault("events", [])
    recent.append(event_payload)
    player_state["events"] = recent[-50:]
    state["last_event"] = event_payload
    write_grim_state(paths, state)
    record_context_violation(paths, player, check, parsed.get("log_epoch"))
    update_combination_window(paths, options, key, player, event_payload, {"false_positive_contexts": fp_contexts})
    evaluate_grim_threshold_autokick(paths, options, player, vl, fp_contexts, check=check)
    return {"recorded": True, "player": player, "uuid": uuid_value, **scored, "current_score": current, "max_score": player_state["max_score"]}


def rcon_command(options, command):
    if not bool_option(options, "enable_rcon", False):
        return {"sent": False, "reason": "RCON disabled"}
    password = option_text(options, "rcon_password", "")
    if not password:
        return {"sent": False, "reason": "RCON password missing"}
    port = int_option(options, "rcon_port", 25575, 1, 65535)
    try:
        result = subprocess.run(
            ["rcon-cli", "--host", "127.0.0.1", "--port", str(port), "--password", password, command],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception as exc:
        return {"sent": False, "reason": str(exc)}
    if result.returncode != 0:
        return {"sent": False, "reason": (result.stdout or result.stderr or "RCON failed").strip()}
    return {"sent": True, "reason": (result.stdout or "").strip()}


def parse_rcon_list_players(output):
    if ":" not in str(output or ""):
        return []
    names = str(output).split(":", 1)[1].strip()
    if not names:
        return []
    return [name for name in (safe_player(part) for part in names.split(",")) if name]


def ops_from_file(paths):
    try:
        data = json.loads((paths["data"] / "ops.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(data, list):
        return set()
    return {
        name.lower()
        for name in (safe_player(item.get("name")) for item in data if isinstance(item, dict))
        if name
    }


def message_from_say_command(command):
    text = str(command or "").strip()
    return text[4:].strip() if text.lower().startswith("say ") else text


def tellraw_command(player, message):
    return f"tellraw {player} " + json.dumps({"text": message}, ensure_ascii=False)


def rcon_security_alert(options, command, paths=None, severity="medium"):
    options = effective_anticheat_config(options)
    if not options["security_enabled"]:
        return {"sent": False, "reason": "Security disabled"}
    target = option_text(options, "rcon_alert_target", "all")
    if target not in {"off", "all", "ops", "named_players"}:
        target = "all"
    order = {"low": 1, "medium": 2, "high": 3}
    min_severity = option_text(options, "rcon_alert_min_severity", "medium")
    if order.get(str(severity or "medium"), 2) < order.get(min_severity, 2):
        return {"sent": False, "reason": "below minimum severity"}
    if target == "off":
        return {"sent": False, "reason": "RCON alerts disabled by target"}
    if target == "all":
        return rcon_command(options, command)
    paths = paths or data_paths(os.environ.get("MC_DATA_DIR", "/media/minecraft-java"))
    message = message_from_say_command(command)
    recipients = []
    if target == "named_players":
        recipients = [safe_player(part) for part in option_text(options, "rcon_alert_players", "").split(",")]
        recipients = [name for name in recipients if name]
    elif target == "ops":
        listed = rcon_command(options, "list")
        online = set(parse_rcon_list_players(listed.get("reason", ""))) if listed.get("sent") else set()
        ops = ops_from_file(paths)
        recipients = sorted([name for name in online if name.lower() in ops], key=str.lower)
    if not recipients:
        return {"sent": False, "reason": f"no {target} recipients online"}
    results = [rcon_command(options, tellraw_command(player, message)) for player in recipients]
    sent = sum(1 for item in results if item.get("sent"))
    return {"sent": bool(sent), "reason": f"sent to {sent}/{len(recipients)} recipients", "recipients": recipients}


def maybe_save_stats_before_scan(paths, options, cooldown=120):
    if not bool_option(options, "xray_suspicion_rcon_save_before_scan", True):
        return {"attempted": False, "reason": "disabled"}
    state = read_xray_state(paths)
    now = time.time()
    last_save = float(state.get("last_rcon_save_before_scan") or 0)
    if now - last_save < cooldown:
        return {"attempted": False, "reason": "cooldown"}
    result = rcon_command(options, "save-all")
    state["last_rcon_save_before_scan"] = now
    state["last_rcon_save_before_scan_result"] = result
    write_xray_state(paths, state)
    return {"attempted": True, **result}


@security_locked(0)
def record_xray_observation(paths, options, observation):
    if not bool_option(options, "xray_suspicion_enabled", True):
        return {"recorded": False, "reason": "xray suspicion disabled"}
    player = safe_player(observation.get("player"))
    block = normalized_block(observation.get("block"))
    rules = load_xray_rules(paths, options)
    if not player or block not in tracked_xray_blocks(rules):
        return {"recorded": False, "reason": "not a tracked ore observation"}
    visible = observation.get("visible")
    visible = visible if isinstance(visible, bool) else None
    timestamp = float(observation.get("timestamp_epoch") or time.time())
    window_seconds = int(rules.get("window_minutes") or 20) * 60
    threshold = int(rules.get("alert_threshold") or 120)
    cooldown = int(rules.get("alert_cooldown_seconds") or 300)
    world = active_world_name(options, paths["data"])
    state = read_xray_state(paths)
    players = state.setdefault("players", {})
    player_state = players.setdefault(player, {"observations": [], "last_alert": 0})
    observations = score_xray_observations(player_state.get("observations", []), rules, timestamp, world)["observations"]
    observations.append(
        {
            "timestamp": observation.get("timestamp") or iso_now(),
            "timestamp_epoch": timestamp,
            "block": block,
            "visible": visible,
            "world": world,
            "weight": xray_weight(block, visible, rules),
            "location": observation.get("location"),
            "source": observation.get("source") or "api",
        }
    )
    scored = score_xray_observations(observations, rules, timestamp, world)
    player_state["observations"] = scored["observations"]
    player_state["score"] = scored["score"]
    player_state["max_score"] = max(int(player_state.get("max_score") or 0), int(scored["score"] or 0))
    player_state["last_seen"] = iso_now()
    player_state["last_block"] = block
    player_state["hidden_hits"] = scored["hidden_hits"]
    player_state["unknown_visibility_hits"] = scored["unknown_visibility_hits"]
    player_state["ore_hits"] = scored["ore_hits"]
    alert = None
    if scored["score"] >= threshold and timestamp - float(player_state.get("last_alert") or 0) >= cooldown:
        command = build_xray_alert_command(player, scored["score"], block)
        rcon = {"sent": False, "reason": "RCON alerts disabled"}
        if bool_option(options, "xray_suspicion_rcon_alerts", True):
            rcon = rcon_security_alert(options, command, paths, severity_for_score(scored["score"]))
        alert = {"threshold": threshold, "command": command, "rcon": rcon}
        player_state["last_alert"] = timestamp
        append_event(
            paths,
            {
                "player": player,
                "check": "XraySuspicion",
                "category": "Mining",
                "violation_level": scored["score"],
                "verbose": f"Cheatverdacht: {scored['hidden_hits']} hidden ore hits, {scored['ore_hits']} tracked ore hits in {window_seconds // 60} minutes",
                "action": "xray_suspicion_alert",
                "source_type": "xray",
                "score_delta": scored["score"],
                "security_score_current": scored["score"],
                "severity": severity_for_score(scored["score"]),
                "confidence": "medium",
                "source": observation.get("source") or "api",
                "raw": json.dumps({"block": block, "score": scored["score"], "alert": alert}, ensure_ascii=False),
            },
        )
    else:
        append_event(
            paths,
            {
                "player": player,
                "check": "XraySuspicion",
                "category": "Mining",
                "violation_level": scored["score"],
                "verbose": f"Tracked ore break: {block}; score {scored['score']}",
                "action": "xray_suspicion_observation",
                "source_type": "xray",
                "score_delta": xray_weight(block, visible, rules),
                "security_score_current": scored["score"],
                "severity": severity_for_score(scored["score"]),
                "confidence": "medium",
                "source": observation.get("source") or "api",
                "raw": json.dumps({"block": block, "visible": visible, "score": scored["score"]}, ensure_ascii=False),
            },
        )
    write_xray_state(paths, state)
    return {
        "recorded": True,
        "player": player,
        "block": block,
        "score": scored["score"],
        "threshold": threshold,
        "hidden_hits": scored["hidden_hits"],
        "unknown_visibility_hits": scored["unknown_visibility_hits"],
        "ore_hits": scored["ore_hits"],
        "alert": alert,
    }


def xray_suspicion_status(options, paths):
    options = effective_anticheat_config(options)
    paths = runtime_data_paths(options, paths)
    enabled = bool_option(options, "security_enabled", True) and bool_option(options, "xray_suspicion_enabled", True)
    rules = load_xray_rules(paths, options)
    threshold = int(rules.get("alert_threshold") or 120)
    tracked_blocks = tracked_xray_blocks(rules)
    state = read_xray_state(paths)
    active_world = active_world_name(options, paths["data"])
    stats_dir = paths["data"] / active_world / "stats"
    stats_dirs = xray_stats_dirs(paths, options)
    uuid_names = player_names_by_uuid(paths)
    stat_players = state.get("stat_players") if isinstance(state.get("stat_players"), dict) else {}
    active_prefixes = []
    for stats_path in stats_dirs:
        try:
            active_prefixes.append(stats_path.relative_to(paths["data"]).as_posix().lower().rstrip("/") + "/")
        except ValueError:
            continue
    baselines = []
    for key, snapshot in (state.get("stat_snapshots") or {}).items():
        if not isinstance(snapshot, dict):
            continue
        if active_prefixes and not any(str(key).lower().startswith(prefix) for prefix in active_prefixes):
            continue
        total = sum(int(snapshot.get(block) or 0) for block in tracked_blocks)
        if total <= 0:
            continue
        baselines.append(
            {
                "player": stat_players.get(key) or uuid_names.get(key) or uuid_names.get(Path(str(key)).stem) or uuid_names.get(Path(str(key)).stem.replace("-", "")) or Path(str(key)).stem.replace("-", "")[:12],
                "tracked_total": total,
                "diamond_ore": int(snapshot.get("minecraft:diamond_ore") or 0),
                "deepslate_diamond_ore": int(snapshot.get("minecraft:deepslate_diamond_ore") or 0),
                "ancient_debris": int(snapshot.get("minecraft:ancient_debris") or 0),
                "gold_ore": int(snapshot.get("minecraft:gold_ore") or 0) + int(snapshot.get("minecraft:deepslate_gold_ore") or 0) + int(snapshot.get("minecraft:nether_gold_ore") or 0),
            }
        )
    baselines.sort(key=lambda item: item["tracked_total"], reverse=True)
    players = []
    changed = False
    for name, payload in (state.get("players") or {}).items():
        if not isinstance(payload, dict):
            continue
        scored = score_xray_observations(payload.get("observations", []), rules, world=active_world)
        payload["observations"] = scored["observations"]
        payload["score"] = scored["score"]
        payload["hidden_hits"] = scored["hidden_hits"]
        payload["unknown_visibility_hits"] = scored["unknown_visibility_hits"]
        payload["ore_hits"] = scored["ore_hits"]
        changed = True
        if scored["ore_hits"] <= 0 and scored["score"] <= 0:
            continue
        players.append(
            {
                "player": name,
                "score": scored["score"],
                "max_score": max(int(payload.get("max_score") or 0), int(scored["score"] or 0)),
                "hidden_hits": scored["hidden_hits"],
                "unknown_visibility_hits": scored["unknown_visibility_hits"],
                "ore_hits": scored["ore_hits"],
                "last_seen": payload.get("last_seen"),
                "last_block": payload.get("last_block"),
                "alerting": scored["score"] >= threshold,
            }
        )
    if changed:
        write_xray_state(paths, state)
    players.sort(key=lambda item: item["score"], reverse=True)
    return {
        "enabled": enabled,
        "threshold": threshold,
        "window_minutes": int(rules.get("window_minutes") or 20),
        "rcon_alerts": bool_option(options, "xray_suspicion_rcon_alerts", True),
        "alert_cooldown_seconds": int(rules.get("alert_cooldown_seconds") or 300),
        "rules": rules,
        "tracked_players": len(players),
        "top_players": players[:10],
        "active_world": active_world,
        "stats_dir": str(stats_dir),
        "stats_dirs": [str(item) for item in stats_dirs],
        "data_source": "minecraft_stats_api_or_bridge" if stats_dirs else "api_or_bridge",
        "stats_polling": bool(stats_dirs),
        "last_stats_scan": state.get("last_stats_scan"),
        "last_stats_files_scanned": int(state.get("last_stats_files_scanned") or 0),
        "last_stats_tracked_total": int(state.get("last_stats_tracked_total") or 0),
        "baseline_players": baselines[:10],
        "last_rcon_save_before_scan_result": state.get("last_rcon_save_before_scan_result"),
        "warning": None if players or stats_dirs else "No block-break observation source is active yet",
    }


@security_locked(0)
@security_locked(0)
def collect_xray_bridge_events(paths, options, max_new=200):
    text = read_latest_log(paths)
    if not text:
        return 0
    # Persist source-line identities separately from the clearable event display.
    lines = text.splitlines()[-3000:]
    line_hashes = {hashlib.sha256(line.encode("utf-8")).hexdigest() for line in lines}
    state = read_xray_state(paths)
    existing_hashes = set(state.get("bridge_seen", [])) & line_hashes
    added = 0
    for line in lines:
        body = trusted_server_log_body(line)
        if body is None or not body.startswith("[HAMinecraftBridge] "):
            continue
        raw_hash = hashlib.sha256(line.encode("utf-8")).hexdigest()
        if raw_hash in existing_hashes:
            continue
        try:
            payload = json.loads(body[len("[HAMinecraftBridge] "):])
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or payload.get("type") != "block_break":
            continue
        result = record_xray_observation(
            paths,
            options,
            {
                "player": payload.get("player"),
                "block": payload.get("block"),
                "visible": payload.get("visible", False),
                "location": payload.get("location"),
                "source": "bridge_log",
            },
        )
        if result.get("recorded"):
            existing_hashes.add(raw_hash)
            state = read_xray_state(paths)
            state["bridge_seen"] = sorted(existing_hashes)
            write_xray_state(paths, state)
            added += 1
        if added >= max_new:
            break
    return added


def player_names_by_uuid(paths):
    usercache = paths["data"] / "usercache.json"
    names = {}
    try:
        data = json.loads(usercache.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return names
    if not isinstance(data, list):
        return names
    for entry in data:
        if not isinstance(entry, dict):
            continue
        uuid_value = str(entry.get("uuid") or "").lower()
        name = safe_player(entry.get("name"))
        if uuid_value and name:
            names[uuid_value] = name
            names[uuid_value.replace("-", "")] = name
    return names


def stat_file_player_name(path, uuid_names):
    key = path.stem.lower()
    compact = key.replace("-", "")
    return uuid_names.get(key) or uuid_names.get(compact) or compact[:12]


def xray_stats_dirs(paths, options):
    root = runtime_data_paths(options, paths)["data"]
    active_world = active_world_name(options, paths["data"])
    candidates = [
        root / active_world / "stats",
        root / active_world / "players" / "stats",
    ]
    seen = set()
    result = []
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_dir():
            result.append(candidate)
    return result


def stat_snapshot_key(paths, stat_file):
    try:
        return stat_file.relative_to(paths["data"]).as_posix().lower()
    except ValueError:
        return stat_file.name.lower()


def mined_stats_from_file(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    stats = data.get("stats") or {}
    mined = stats.get("minecraft:mined") or stats.get("minecraft:mine_block") or {}
    return mined if isinstance(mined, dict) else {}


@security_locked(0)
def collect_xray_stats_events(paths, options, max_new=200):
    paths = runtime_data_paths(options, paths)
    if max_new <= 0 or not bool_option(options, "xray_suspicion_enabled", True):
        return 0
    stats_dirs = xray_stats_dirs(paths, options)
    if not stats_dirs:
        return 0
    maybe_save_stats_before_scan(paths, options)
    rules = load_xray_rules(paths, options)
    tracked_blocks = tracked_xray_blocks(rules)
    state = read_xray_state(paths)
    snapshots = state.setdefault("stat_snapshots", {})
    stat_players = state.setdefault("stat_players", {})
    uuid_names = player_names_by_uuid(paths)
    added = 0
    changed = False
    scanned_files = 0
    tracked_total = 0
    for stats_dir in stats_dirs:
        for stat_file in sorted(stats_dir.glob("*.json"), key=lambda item: item.name.lower()):
            scanned_files += 1
            current = mined_stats_from_file(stat_file)
            if not current:
                continue
            key = stat_snapshot_key(paths, stat_file)
            player = stat_file_player_name(stat_file, uuid_names)
            stat_players[key] = player
            previous = snapshots.get(key)
            tracked_current = {block: int(current.get(block) or 0) for block in tracked_blocks}
            tracked_total += sum(tracked_current.values())
            if not isinstance(previous, dict):
                snapshots[key] = tracked_current
                changed = True
                continue
            for block, count in tracked_current.items():
                delta = count - int(previous.get(block) or 0)
                if delta <= 0:
                    previous[block] = count  # A reset starts a new counter baseline.
                    continue
                for _index in range(min(delta, 25)):
                    result = record_xray_observation(
                        paths,
                        options,
                        {
                            "player": player,
                            "block": block,
                            "visible": None,
                            "source": "minecraft_stats",
                        },
                    )
                    if result.get("recorded"):
                        added += 1
                        previous[block] = int(previous.get(block) or 0) + 1
                    if added >= max_new:
                        break
                if added >= max_new:
                    break
            snapshots[key] = previous
            changed = True
            if added >= max_new:
                break
        if added >= max_new:
            break
    latest_state = read_xray_state(paths)
    if changed:
        latest_state["stat_snapshots"] = snapshots
        latest_state["stat_players"] = stat_players
    latest_state["last_stats_scan"] = iso_now()
    latest_state["last_stats_files_scanned"] = scanned_files
    latest_state["last_stats_tracked_total"] = tracked_total
    write_xray_state(paths, latest_state)
    return added


def xray_runtime_summary(payload):
    if not isinstance(payload, dict):
        return None
    xray = payload.get("xray_suspicion") or {}
    if not isinstance(xray, dict) or not xray.get("enabled"):
        return None
    if not xray.get("stats_polling"):
        return (
            "Xray-Stats: keine Minecraft-Stats-Quelle gefunden "
            f"(Welt={xray.get('active_world') or 'unbekannt'}, Pfad={xray.get('stats_dir') or 'unbekannt'}); "
            "API/Bridge wartet auf Beobachtungen"
        )
    last_scan = xray.get("last_stats_scan") or "noch kein Scan"
    baseline_count = len(xray.get("baseline_players") or [])
    stats_dirs = xray.get("stats_dirs") or [xray.get("stats_dir")]
    stats_dir_text = ", ".join(str(item) for item in stats_dirs if item) or "unbekannt"
    return (
        "Xray-Stats: aktiv "
        f"(Welt={xray.get('active_world') or 'unbekannt'}, Scan={last_scan}, "
        f"Dateien={int(xray.get('last_stats_files_scanned') or 0)}, "
        f"Erzzaehler={int(xray.get('last_stats_tracked_total') or 0)}, "
        f"Verdachtsspieler={int(xray.get('tracked_players') or 0)}, "
        f"Baseline-Spieler={baseline_count}, Pfade={stats_dir_text})"
    )


RUNTIME_SUMMARY_REPEAT_SECONDS = 600


def runtime_summary_stable_key(summary):
    # Scan=<Zeitstempel> aendert sich bei jedem Scan und darf nicht verglichen werden.
    return re.sub(r"Scan=[^,)]*(, |(?=\)))", "", summary)


def log_runtime_summary_if_changed(paths, payload):
    summary = xray_runtime_summary(payload)
    if not summary:
        return
    stable = runtime_summary_stable_key(summary)
    state = read_xray_state(paths)
    # Altzustand ohne last_runtime_summary_stable: aus last_runtime_summary ableiten.
    previous = state.get("last_runtime_summary_stable")
    if previous is None and isinstance(state.get("last_runtime_summary"), str):
        previous = runtime_summary_stable_key(state["last_runtime_summary"])
    now = time.time()
    try:
        last_at = float(state.get("last_runtime_summary_at") or 0)
    except (TypeError, ValueError):
        last_at = 0.0
    if previous == stable and 0 <= now - last_at < RUNTIME_SUMMARY_REPEAT_SECONDS:
        return
    state["last_runtime_summary"] = summary
    state["last_runtime_summary_stable"] = stable
    state["last_runtime_summary_at"] = now
    write_xray_state(paths, state)
    log(summary)


@security_locked(0)
def import_current_xray_stats(paths, options, max_new=500):
    stats_dirs = xray_stats_dirs(paths, options)
    if not stats_dirs:
        return {"imported": 0, "reason": "stats directory not found"}
    maybe_save_stats_before_scan(paths, options, cooldown=0)
    rules = load_xray_rules(paths, options)
    tracked_blocks = tracked_xray_blocks(rules)
    uuid_names = player_names_by_uuid(paths)
    state = read_xray_state(paths)
    snapshots = state.setdefault("stat_snapshots", {})
    stat_players = state.setdefault("stat_players", {})
    imported = 0
    scanned_files = 0
    tracked_total = 0
    for stats_dir in stats_dirs:
        for stat_file in sorted(stats_dir.glob("*.json"), key=lambda item: item.name.lower()):
            scanned_files += 1
            current = mined_stats_from_file(stat_file)
            if not current:
                continue
            player = stat_file_player_name(stat_file, uuid_names)
            key = stat_snapshot_key(paths, stat_file)
            stat_players[key] = player
            tracked_current = {block: int(current.get(block) or 0) for block in tracked_blocks}
            tracked_total += sum(tracked_current.values())
            for block, count in tracked_current.items():
                if count <= 0:
                    continue
                for _index in range(min(count, 25)):
                    result = record_xray_observation(
                        paths,
                        options,
                        {
                            "player": player,
                            "block": block,
                            "visible": None,
                            "source": "minecraft_stats_import",
                        },
                    )
                    if result.get("recorded"):
                        imported += 1
                    if imported >= max_new:
                        break
                if imported >= max_new:
                    break
            snapshots[key] = tracked_current
            if imported >= max_new:
                break
        if imported >= max_new:
            break
    latest_state = read_xray_state(paths)
    latest_state["stat_snapshots"] = snapshots
    latest_state["stat_players"] = stat_players
    latest_state["last_stats_scan"] = iso_now()
    latest_state["last_stats_import"] = iso_now()
    latest_state["last_stats_files_scanned"] = scanned_files
    latest_state["last_stats_tracked_total"] = tracked_total
    write_xray_state(paths, latest_state)
    return {"imported": imported, "reason": None, "status": xray_suspicion_status(options, paths)}


@security_locked(0)
def reset_xray_suspicion(paths):
    try:
        paths["xray_state"].unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise RuntimeError(f"Could not reset Xray suspicion state: {exc}") from exc
    return {"reset": True, "message": "Xray suspicion score reset. The next stats scan will create a fresh baseline."}


@security_locked(0)
def reset_xray_player(paths, player):
    player = safe_player(player)
    if not player:
        raise RuntimeError("Invalid player name")
    state = read_xray_state(paths)
    players = state.get("players")
    if isinstance(players, dict):
        players.pop(player, None)
    append_event(paths, {"player": player, "check": "XraySuspicion", "category": "Admin", "action": "xray_score_reset", "source": "ingress", "source_type": "admin", "verbose": "Xray current score reset"})
    write_xray_state(paths, state)
    return {"reset": True, "player": player}


@security_locked(0)
def reset_player_max_score(paths, player):
    player = safe_player(player)
    if not player:
        raise RuntimeError("Invalid player name")
    state = read_xray_state(paths)
    resets = state.setdefault("max_score_resets", {})
    resets[player] = time.time()
    append_event(paths, {"player": player, "check": "SecurityScore", "category": "Admin", "action": "max_score_reset", "source": "ingress", "source_type": "admin", "verbose": "Security max score reset"})
    write_xray_state(paths, state)
    return {"reset": True, "player": player, "reset_epoch": resets[player]}


@security_locked(0)
def reset_grim_player(paths, player, target="both"):
    player = safe_player(player)
    if not player:
        raise RuntimeError("Invalid player name")
    state = read_grim_state(paths)
    key = player_key_for_event(paths, player)
    players = state.setdefault("players", {})
    payload = players.get(key)
    if not isinstance(payload, dict):
        for candidate_key, candidate in players.items():
            if isinstance(candidate, dict) and str(candidate.get("player") or "").lower() == player.lower():
                key = candidate_key
                payload = candidate
                break
    if not isinstance(payload, dict):
        payload = players.setdefault(key, {"player": player, "current_score": 0, "max_score": 0, "last_vl_by_check": {}, "check_counts": {}, "events": []})
    target = str(target or "both").lower()
    if target in {"current", "both"}:
        payload["current_score"] = 0
        payload["last_vl_by_check"] = {}
    if target in {"max", "both"}:
        payload["max_score"] = 0
    append_event(paths, {"player": player, "uuid": payload.get("uuid"), "check": "GrimScore", "category": "Admin", "action": f"grim_{target}_score_reset", "source": "ingress", "source_type": "admin", "verbose": f"Grim {target} score reset"})
    write_grim_state(paths, state)
    return {"reset": True, "player": player, "target": target}


@security_locked(0)
def reset_security_player(paths, player, target="both"):
    player = safe_player(player)
    if not player:
        raise RuntimeError("Invalid player name")
    if target in {"current", "both"}:
        reset_xray_player(paths, player)
        reset_grim_player(paths, player, "current")
    if target in {"max", "both"}:
        reset_player_max_score(paths, player)
        reset_grim_player(paths, player, "max")
    append_event(paths, {"player": player, "check": "SecurityScore", "category": "Admin", "action": f"security_{target}_score_reset", "source": "ingress", "source_type": "admin", "verbose": f"Security {target} score reset"})
    return {"reset": True, "player": player, "target": target}


def grim_score_status(options, paths):
    enabled = bool_option(options, "security_enabled", True) and bool_option(options, "grim_enabled", True)
    state = read_grim_state(paths)
    rows = []
    for key, payload in (state.get("players") or {}).items():
        if not isinstance(payload, dict):
            continue
        rows.append(
            {
                "key": key,
                "player": payload.get("player") or key,
                "uuid": payload.get("uuid") or (key if re.fullmatch(r"[0-9a-f-]{32,36}", str(key)) else ""),
                "score": int(payload.get("current_score") or 0),
                "max_score": int(payload.get("max_score") or 0),
                "last_seen": payload.get("last_seen"),
                "last_event": payload.get("last_event") or {},
                "top_checks": sorted((payload.get("check_counts") or {}).items(), key=lambda item: int(item[1] or 0), reverse=True)[:8],
            }
        )
    rows.sort(key=lambda item: item["score"], reverse=True)
    return {"enabled": enabled, "tracked_players": len(rows), "top_players": rows[:10], "players": rows, "last_event": state.get("last_event")}


def security_overview_status(options, paths):
    xray = xray_suspicion_status(options, paths)
    grim = grim_score_status(options, paths)
    events = get_security_events(paths, limit=5000)
    by_player = {}
    for item in xray.get("top_players") or []:
        name = str(item.get("player") or "")
        entry = by_player.setdefault(name, {"player": name, "xray_score_current": 0, "xray_score_max": 0, "grim_score_current": 0, "grim_score_max": 0})
        entry["xray_score_current"] = int(item.get("score") or 0)
        entry["xray_score_max"] = int(item.get("max_score") or item.get("score") or 0)
    for item in grim.get("players") or []:
        name = str(item.get("player") or "")
        entry = by_player.setdefault(name, {"player": name, "xray_score_current": 0, "xray_score_max": 0, "grim_score_current": 0, "grim_score_max": 0})
        entry["uuid"] = item.get("uuid") or entry.get("uuid", "")
        entry["grim_score_current"] = int(item.get("score") or 0)
        entry["grim_score_max"] = int(item.get("max_score") or 0)
        entry["last_grim_event"] = item.get("last_event") or {}
    for event in events:
        player = str(event.get("player") or "")
        if not player:
            continue
        entry = by_player.setdefault(player, {"player": player, "xray_score_current": 0, "xray_score_max": 0, "grim_score_current": 0, "grim_score_max": 0})
        if not entry.get("last_security_event"):
            entry["last_security_event"] = event
        if event.get("source_type") == "grim" and not entry.get("last_grim_event"):
            entry["last_grim_event"] = event
        if (event.get("source_type") == "xray" or str(event.get("check") or "") == "XraySuspicion") and not entry.get("last_xray_event"):
            entry["last_xray_event"] = event
    players = []
    for entry in by_player.values():
        entry["security_score_current"] = int(entry.get("xray_score_current") or 0) + int(entry.get("grim_score_current") or 0)
        entry["security_score_max"] = int(entry.get("xray_score_max") or 0) + int(entry.get("grim_score_max") or 0)
        players.append(entry)
    players.sort(key=lambda item: item["security_score_current"], reverse=True)
    alerts = [
        event for event in events
        if event.get("source_type") in {"grim", "xray", "admin"} or event.get("check") in {"XraySuspicion", "GrimScore", "SecurityScore"}
    ]
    return {"players": players, "alerts": alerts[:300], "grim": grim, "xray": xray}


def autokick_status(options, paths):
    finalize_stale_combinations(paths, options)
    config = read_autokick_config(paths)
    root = config["security_autokick"]
    stats = read_combination_stats(paths)
    for key in stats:
        ensure_combination_rule(paths, key)
    config = read_autokick_config(paths)
    root = config["security_autokick"]
    combinations = []
    keys = set(stats) | set(root.get("rules") or {})
    for key in sorted(keys, key=str.lower):
        stat = stats.get(key) if isinstance(stats.get(key), dict) else {}
        rule = root.get("rules", {}).get(key) or sanitize_autokick_rule({}, root.get("default_cooldown_seconds", 300))
        counts = stat.get("confidence_counts") if isinstance(stat.get("confidence_counts"), dict) else {}
        common_confidence = max(counts.items(), key=lambda item: int(item[1] or 0))[0] if counts else stat.get("last_confidence", "-")
        combinations.append(
            {
                "key": key,
                "label": combination_label(key),
                "first_seen": stat.get("first_seen"),
                "last_seen": stat.get("last_seen"),
                "occurrence_count": int(stat.get("occurrence_count") or 0),
                "affected_players": int(stat.get("affected_players") or 0),
                "last_player": stat.get("last_player", ""),
                "last_confidence": stat.get("last_confidence", ""),
                "common_confidence": common_confidence,
                "confidence_counts": counts,
                "last_kick": stat.get("last_kick"),
                "rule": rule,
            }
        )
    combinations.sort(key=lambda item: (not item["rule"].get("autokick"), -(item["occurrence_count"]), str(item.get("last_seen") or "")), reverse=False)
    return {"config": root, "combinations": combinations}


@security_locked(0)
def update_autokick_global(paths, payload):
    config = read_autokick_config(paths)
    root = config["security_autokick"]
    before = copy.deepcopy(root)
    if "enabled" in payload:
        root["enabled"] = bool(payload.get("enabled"))
    for key, minimum, maximum in (
        ("combination_window_seconds", 5, 300),
        ("combination_settle_seconds", 1, 60),
        ("default_cooldown_seconds", 0, 86400),
    ):
        if key in payload:
            root[key] = max(minimum, min(maximum, int(payload.get(key) or root.get(key) or minimum)))
    write_autokick_config(paths, config)
    append_event(paths, {"check": "Autokick", "category": "Admin", "action": "autokick_global_updated", "source": "ingress", "source_type": "admin", "details": {"old": json.dumps(before, ensure_ascii=False), "new": json.dumps(root, ensure_ascii=False)}, "verbose": "Autokick global configuration updated"})
    return autokick_status({}, paths)


@security_locked(0)
def update_autokick_rule(paths, key, payload):
    combo_key = build_combination_key(str(key or "").split("|"))
    if not combo_key:
        raise RuntimeError("Invalid combination key")
    config = read_autokick_config(paths)
    root = config["security_autokick"]
    before = copy.deepcopy(root.get("rules", {}).get(combo_key) or {})
    incoming = dict(before)
    incoming.update(payload if isinstance(payload, dict) else {})
    root.setdefault("rules", {})[combo_key] = sanitize_autokick_rule(incoming, root.get("default_cooldown_seconds", 300))
    write_autokick_config(paths, config)
    append_event(paths, {"check": "AutokickRule", "category": "Admin", "action": "autokick_rule_updated", "source": "ingress", "source_type": "admin", "details": {"rule": combo_key, "old": json.dumps(before, ensure_ascii=False), "new": json.dumps(root["rules"][combo_key], ensure_ascii=False)}, "verbose": f"Autokick rule updated: {combination_label(combo_key)}"})
    return autokick_status({}, paths)


@security_locked(0)
def reset_combination_stats(paths, key=None):
    stats = read_combination_stats(paths)
    if key:
        combo_key = build_combination_key(str(key).split("|"))
        stats.pop(combo_key, None)
    else:
        stats = {}
    write_combination_stats(paths, stats)
    append_event(paths, {"check": "AutokickStats", "category": "Admin", "action": "combination_stats_reset", "source": "ingress", "source_type": "admin", "details": {"rule": key or "all"}, "verbose": "Combination stats reset"})
    return autokick_status({}, paths)


@security_locked(0)
def reset_autokick_rule(paths, key):
    combo_key = build_combination_key(str(key or "").split("|"))
    if not combo_key:
        raise RuntimeError("Invalid combination key")
    config = read_autokick_config(paths)
    config["security_autokick"].setdefault("rules", {})[combo_key] = sanitize_autokick_rule({}, config["security_autokick"].get("default_cooldown_seconds", 300))
    write_autokick_config(paths, config)
    append_event(paths, {"check": "AutokickRule", "category": "Admin", "action": "autokick_rule_reset", "source": "ingress", "source_type": "admin", "details": {"rule": combo_key}, "verbose": f"Autokick rule reset: {combination_label(combo_key)}"})
    return autokick_status({}, paths)


@security_locked(0)
def delete_combination(paths, key):
    combo_key = build_combination_key(str(key or "").split("|"))
    config = read_autokick_config(paths)
    config["security_autokick"].setdefault("rules", {}).pop(combo_key, None)
    write_autokick_config(paths, config)
    stats = read_combination_stats(paths)
    stats.pop(combo_key, None)
    write_combination_stats(paths, stats)
    append_event(paths, {"check": "AutokickRule", "category": "Admin", "action": "combination_deleted", "source": "ingress", "source_type": "admin", "details": {"rule": combo_key}, "verbose": f"Combination deleted: {combination_label(combo_key)}"})
    return autokick_status({}, paths)


@security_locked(0)
def disable_all_autokick_rules(paths):
    config = read_autokick_config(paths)
    for rule in (config["security_autokick"].get("rules") or {}).values():
        if isinstance(rule, dict):
            rule["autokick"] = False
    write_autokick_config(paths, config)
    append_event(paths, {"check": "AutokickRule", "category": "Admin", "action": "all_autokick_rules_disabled", "source": "ingress", "source_type": "admin", "verbose": "All autokick rules disabled"})
    return autokick_status({}, paths)


def get_security_events(paths, limit=100):
    if not paths["events"].is_file():
        return []
    rows = []
    with paths["events"].open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows[-max(1, int(limit)) :][::-1]


def grim_startup_noise(line):
    text = str(line or "")
    return bool(
        re.search(
            r"(Deprecated Grim command-execute|Failed to load PacketEventsInit|Failed to start PacketManager|Failed to register commands|"
            r"SLF4J\(W\)|Loading PacketEvents|Loaded packetevents|Registering packets|Registering tick schedulers|Grim Version:|"
            r"You are using the latest version of GrimAC|New GrimAC version found|Your server software is preventing us)",
            text,
            re.IGNORECASE,
        )
    )


def security_event_noise(event):
    if not isinstance(event, dict):
        return True
    if event.get("source") != "logparser" or event.get("action") != "detected":
        return False
    raw = str(event.get("raw") or event.get("verbose") or "")
    if grim_startup_noise(raw):
        return True
    if event.get("player") == "to" and not event.get("check"):
        return True
    return not (event.get("player") and event.get("check") and event.get("violation_level") is not None)


def parse_grim_violation_line(line):
    # Accept only an alert immediately following a known server log header.
    # Never search inside chat, commands or arbitrary plugin messages.
    match = re.fullmatch(
        r"\[\d{2}:\d{2}:\d{2}(?: INFO\]|\] \[[^\]\r\n]+/INFO\]):\s*"
        r"(?:\[GrimAC\]\s*|Grim\s+(?:(?:»|Â»)\s*)?)"
        r"(?P<player>[A-Za-z0-9_.]{1,32})\s+failed\s+"
        r"(?P<check>[A-Za-z][A-Za-z0-9_.-]{1,48})\s+"
        r"(?:\(x(?P<count>\d+)\)|VL[:= ]+(?P<vl>\d+))(?P<details>[^\r\n]*)",
        str(line).rstrip("\r\n"),
    )
    if not match:
        return None
    return {"player": match.group("player"), "check": match.group("check"),
            "violation_level": int(match.group("count") or match.group("vl")),
            "details": parse_grim_details(match.group("details"))}


@security_locked(0)
def collect_grim_log_events(paths, options=None, max_new=100):
    options = options or {}
    log_path = paths["data"] / "logs" / "latest.log"
    if not log_path.is_file():
        return 0
    cursor = safe_read_json(paths["grim_cursor"], {})
    added = 0
    now = float(security_now())
    try:
        with log_path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            identity = [stat.st_dev, stat.st_ino]
            offset = int(cursor.get("offset") or 0)
            if not cursor:
                # Upgrade/startup baseline: old log entries must not cause kicks.
                offset = stat.st_size
                handle.seek(max(0, offset - 1))
                cursor["skip_partial"] = bool(offset and handle.read(1) != b"\n")
            elif (cursor.get("identity") != identity or offset > stat.st_size
                  or log_cursor_anchor(handle, offset) != cursor.get("anchor")):
                # Rename rotation or copy/truncate, even if already grown again.
                offset = 0
                cursor["skip_partial"] = False
            handle.seek(offset)
            scanned = 0
            while cursor.get("identity") is not None and added < max_new and scanned < 500_000:
                line_start = handle.tell()
                raw = handle.readline()
                if not raw or not raw.endswith(b"\n"):
                    handle.seek(line_start)  # Wait for a complete log record.
                    break
                scanned += len(raw)
                if cursor.get("skip_partial"):
                    cursor["skip_partial"] = False
                    continue
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                parsed = parse_grim_violation_line(line)
                if parsed:
                    # Log time, not processing time: stale/replayed lines never trigger.
                    parsed["log_epoch"] = log_line_epoch(line, now)
                    if record_grim_violation(paths, options, parsed, line).get("recorded"):
                        added += 1
                elif context_line_candidate(line):
                    record_context_line(paths, line, now)
            offset = handle.tell()
            cursor.update({"identity": identity, "offset": offset,
                           "anchor": log_cursor_anchor(handle, offset)})
    except OSError:
        return 0
    atomic_write_json(paths["grim_cursor"], cursor)
    return added


def log_cursor_anchor(handle, offset):
    handle.seek(max(0, offset - 256))
    return hashlib.sha256(handle.read(min(offset, 256))).hexdigest()


@security_locked()
def clear_security_events(paths):
    # The processing cursor and cooldowns deliberately survive display clearing.
    atomic_write_text(paths["events"], "")


@security_locked(0)
def trim_events(paths, max_entries):
    events = [event for event in get_security_events(paths, limit=max_entries * 2) if not security_event_noise(event)]
    events = events[:max_entries]
    atomic_write_text(paths["events"], "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in reversed(events)))


@security_locked(1)
def events_status(options, paths):
    options = effective_anticheat_config(options)
    enabled = bool_option(options, "security_enabled", True) and bool_option(options, "grim_event_log_enabled", True)
    max_entries = int_option(options, "grim_event_log_max_entries", DEFAULT_EVENT_LIMIT, 50, 5000)
    observe_learning_phase(paths, options)
    if bool_option(options, "security_enabled", True):
        evaluation_paths = runtime_data_paths(options, paths)
        previous = getattr(_security_lock_local, "suppress_events", False)
        _security_lock_local.suppress_events = not enabled
        try:
            collect_grim_log_events(evaluation_paths, options)
            finalize_stale_combinations(paths, options)
            collect_xray_bridge_events(evaluation_paths, options)
            collect_xray_stats_events(evaluation_paths, options)
        finally:
            _security_lock_local.suppress_events = previous
        if enabled:
            trim_events(paths, max_entries)
    events = get_security_events(paths, limit=max_entries) if enabled else []
    return {
        "enabled": enabled,
        "source": "logparser",
        "stored_entries": len(events),
        "max_entries": max_entries,
        "last_event": events[0]["timestamp"] if events else None,
        "error": None,
    }


def punishments_status(options, paths):
    options = effective_anticheat_config(options)
    managed = bool_option(options, "security_enabled", True) and bool_option(options, "grim_punishments_managed", True)
    if not paths["punishments"].is_file():
        return {
            "managed": managed,
            "initialized": False,
            "file_exists": False,
            "valid": None,
            "categories": 0,
            "commands": 0,
            "public_alerts_detected": False,
            "kick_actions_detected": False,
            "ban_actions_detected": False,
            "last_modified": None,
            "last_backup": newest_backup_iso(paths["backups"], "punishments-*.yml"),
            "reload_supported": False,
            "restart_required": False,
            "warnings": ["Grim has not created punishments.yml yet"],
            "error": None,
        }
    try:
        document = load_punishments(paths)
        commands = sum(len(category["commands"]) for category in document["categories"])
        # Only recognized scheduled commands can act. Comments and words in
        # alert/message arguments are not native kick/ban commands.
        actions = []
        if document["valid"]:
            for category in document["categories"]:
                for command in category["commands"]:
                    match = re.fullmatch(r"\d+:\d+\s+(.+)", command.strip()) if isinstance(command, str) else None
                    if match:
                        actions.append(match[1])
        plugin_kick = any(re.match(r"(?:minecraft:)?kick\s+%player%(?:\s|$)", action, re.IGNORECASE) for action in actions)
        plugin_ban = any(re.match(r"(?:minecraft:)?ban\s+%player%(?:\s|$)", action, re.IGNORECASE) for action in actions)
        return {
            "managed": managed,
            "initialized": True,
            "file_exists": paths["punishments"].is_file(),
            "valid": document["valid"],
            "categories": len(document["categories"]),
            "commands": commands,
            "public_alerts_detected": any(re.match(r"(?:minecraft:)?tellraw\s+@a(?:\s|$)", action, re.IGNORECASE) for action in actions),
            "plugin_kick_actions_detected": plugin_kick,
            "kick_actions_detected": plugin_kick and parse_grim_runtime_status(paths).get("healthy") is True,
            "addon_kick_enabled": False,
            "addon_kick_blocker": "sanction_context_per_player" if options["grim_kick_enabled"] else "profile_or_option",
            "ban_actions_detected": plugin_ban,
            "last_modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(paths["punishments"].stat().st_mtime)) if paths["punishments"].is_file() else None,
            "last_backup": newest_backup_iso(paths["backups"], "punishments-*.yml"),
            "reload_supported": False,
            "restart_required": False,
            "warnings": document["warnings"],
            "error": "; ".join(document["errors"]) if document["errors"] else None,
        }
    except Exception as exc:
        return {"managed": managed, "initialized": paths["punishments"].is_file(), "file_exists": paths["punishments"].is_file(), "valid": False, "categories": 0, "commands": 0, "warnings": [], "error": str(exc)}


def newest_backup_iso(directory, pattern):
    try:
        newest = max(directory.glob(pattern), key=lambda item: item.stat().st_mtime)
    except ValueError:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(newest.stat().st_mtime))


def bedrock_compatibility(options, paths):
    bedrock_enabled = bool_option(options, "bedrock_enabled", False)
    plugins = paths["plugins"]
    geyser = any(path.name.lower().startswith("geyser") for path in plugins.glob("*.jar")) if plugins.is_dir() else False
    floodgate = any(path.name.lower().startswith("floodgate") for path in plugins.glob("*.jar")) if plugins.is_dir() else False
    warning = None
    if bedrock_enabled and bool_option(options, "grim_enabled", True) and bool_option(options, "security_enabled", True):
        warning = "Bedrock players are exempt from Grim checks."
    return {
        "bedrock_enabled": bedrock_enabled,
        "geyser_detected": geyser,
        "floodgate_detected": floodgate,
        "bedrock_players_checked_by_grim": False,
        "warning": warning,
    }


def viaversion_config_path(paths):
    for relative in (
        ("plugins", "ViaVersion", "config.yml"),
        ("plugins", "ViaVersion", "config.yaml"),
    ):
        path = paths["data"].joinpath(*relative)
        if path.is_file():
            return path
    return paths["data"] / "plugins" / "ViaVersion" / "config.yml"


def via_version_status(paths):
    config = viaversion_config_path(paths)
    log_text = read_latest_log(paths)
    detected = config.exists() or "ViaVersion" in log_text
    placement_value = None
    error = None
    if config.is_file():
        try:
            data = safe_load_yaml(config)
            placement_value = data.get("fix-1_21-placement-rotation")
        except Exception as exc:
            error = str(exc)
    log_conflict = "fix-1_21-placement-rotation" in log_text and "GrimAC has detected" in log_text
    enabled = bool(placement_value is True or log_conflict)
    return {
        "detected": detected,
        "config_file": str(config.relative_to(paths["data"])) if config.exists() else None,
        "placement_rotation_fix_enabled": enabled,
        "compatible_with_grim": not enabled,
        "restart_required": False,
        "warning": "ViaVersion fix-1_21-placement-rotation must be disabled for Grim." if enabled else None,
        "error": error,
    }


def fix_viaversion_placement_rotation(paths):
    config = viaversion_config_path(paths)
    if not config.is_file():
        raise RuntimeError("ViaVersion config.yml was not found")
    data = safe_load_yaml(config)
    if data.get("fix-1_21-placement-rotation") is False:
        return via_version_status(paths)
    backup_file(config, paths["backups"])
    data["fix-1_21-placement-rotation"] = False
    text = dump_yaml(data)
    yaml.safe_load(text)
    atomic_write_text(config, text)
    status = via_version_status(paths)
    status["placement_rotation_fix_enabled"] = False
    status["compatible_with_grim"] = True
    status["restart_required"] = True
    status["warning"] = None
    return status


@security_locked(1)
def prepare_security(options, paths):
    options = effective_anticheat_config(options)
    paths["state"].mkdir(parents=True, exist_ok=True)
    if not bool_option(options, "security_enabled", True):
        grim = prepare_grim(options, paths)
        anti = configure_anti_xray(options, paths)
        payload = {
            "enabled": False,
            "healthy": True,
            "restart_required": bool(grim.get("restart_required") or anti.get("restart_required")),
            "warnings": ["Security disabled"],
            "anti_xray": anti,
            "grim": grim,
            "punishments": punishments_status(options, paths),
            "events": events_status(options, paths),
            "xray_suspicion": xray_suspicion_status(options, paths),
            "grim_score": grim_score_status(options, paths),
            "overview": security_overview_status(options, paths),
            "autokick": autokick_status(options, paths),
            "via_version": via_version_status(paths),
            "bedrock_compatibility": bedrock_compatibility(options, paths),
        }
        write_state(paths, {"security": payload, "grim": {"version": grim.get("version"), "installed_version": grim.get("installed_version")}})
        return payload
    anti = configure_anti_xray(options, paths)
    grim = prepare_grim(options, paths)
    punishments = punishments_status(options, paths)
    events = events_status(options, paths)
    via = via_version_status(paths)
    warnings = anti.get("warnings", []) + grim.get("warnings", []) + punishments.get("warnings", [])
    grim_required = bool(grim.get("requested"))
    if grim_required and grim.get("healthy") is None:
        warnings.append("Grim runtime status is not confirmed yet")
    if via.get("warning"):
        warnings.append(via["warning"])
    grim_runtime_ok = (not grim_required) or grim.get("healthy") is True
    payload = {
        "enabled": True,
        "healthy": grim_runtime_ok and not (anti.get("error") or grim.get("error") or punishments.get("error") or via.get("error") or via.get("warning")),
        "restart_required": bool(anti.get("restart_required") or grim.get("restart_required") or punishments.get("restart_required")),
        "warnings": warnings,
        "anti_xray": anti,
        "grim": grim,
        "punishments": punishments,
        "events": events,
        "xray_suspicion": xray_suspicion_status(options, paths),
        "grim_score": grim_score_status(options, paths),
        "overview": security_overview_status(options, paths),
        "autokick": autokick_status(options, paths),
        "via_version": via,
        "bedrock_compatibility": bedrock_compatibility(options, paths),
    }
    write_state(paths, {"security": payload, "grim": {"version": grim.get("version"), "installed_version": grim.get("installed_version")}})
    return payload


@security_locked(1)
def get_security_status(options, paths):
    options = effective_anticheat_config(options)
    stored = read_state(paths).get("security")
    if not isinstance(stored, dict):
        stored = {}
    if not isinstance(stored.get("grim"), dict):
        stored["grim"] = {}
    runtime = parse_grim_runtime_status(paths)
    plugin = plugin_service.status(paths["data"], "grimac")
    stored["grim"]["user_disabled"] = plugin.get("user_disabled", False)
    jars = find_grim_jars(paths["plugins"])
    stored["grim"]["installed"] = bool(jars)
    stored["grim"]["enabled_on_disk"] = bool(jars)
    installed_version = plugin_service.descriptor(jars[0].read_bytes())["version"] if jars else None
    stored["grim"]["installed_version"] = installed_version
    stored["grim"]["version"] = installed_version
    stored["grim"]["restart_required"] = bool(plugin.get("pending"))
    stored["grim"]["requested"] = bool(options["security_enabled"] and bool_option(options, "grim_enabled", True)
                                        and str(options.get("server_type", "PAPER")).upper() != "VANILLA")
    for key in (
        "plugin_discovered",
        "loaded",
        "enabled",
        "packet_manager_active",
        "commands_registered",
        "healthy",
        "runtime_compatible",
        "runtime_detection",
        "detected_server_version_by_grim",
        "runtime_error",
        "grim_reported_update",
        "runtime_version",
    ):
        stored["grim"][key] = runtime.get(key)
    if runtime.get("runtime_error"):
        stored["grim"]["error"] = runtime["runtime_error"]
    if runtime.get("runtime_warnings"):
        stored["grim"]["warnings"] = list(dict.fromkeys((stored["grim"].get("warnings") or []) + runtime["runtime_warnings"]))
    log_update = runtime.get("grim_reported_update")
    current_available = stored["grim"].get("latest_available_version")
    catalog_source = (stored["grim"].get("latest_available_source") == "modrinth"
                      or stored["grim"].get("download_source") == "modrinth")
    if log_update and not catalog_source and (not current_available or version_newer(log_update["version"], current_available)):
        stored["grim"]["latest_available_version"] = log_update["version"]
        stored["grim"]["latest_available_channel"] = log_update["channel"]
        stored["grim"]["latest_available_source"] = "grim_log"
    available_version = stored["grim"].get("latest_available_version")
    stored["grim"]["update_available"] = bool(installed_version and available_version
                                               and version_newer(available_version, installed_version))
    stored["enabled"] = options["security_enabled"]
    stored["anti_xray"] = anti_xray_status(options, paths)
    stored["punishments"] = punishments_status(options, paths)
    stored["events"] = events_status(options, paths)
    stored["xray_suspicion"] = xray_suspicion_status(options, paths)
    stored["grim_score"] = grim_score_status(options, paths)
    stored["overview"] = security_overview_status(options, paths)
    stored["autokick"] = autokick_status(options, paths)
    stored["via_version"] = via_version_status(paths)
    stored["bedrock_compatibility"] = bedrock_compatibility(options, paths)
    stored["sanction_context"] = sanction_context_status(options, paths)
    warnings = []
    for section in ("anti_xray", "grim", "punishments"):
        value = stored.get(section)
        if isinstance(value, dict):
            warnings.extend(value.get("warnings") or [])
    if stored["via_version"].get("warning"):
        warnings.append(stored["via_version"]["warning"])
    stored["warnings"] = list(dict.fromkeys(warnings))
    grim_required = isinstance(stored.get("grim"), dict) and stored["grim"].get("requested")
    if grim_required and stored["grim"].get("healthy") is None:
        stored["warnings"].append("Grim runtime status is not confirmed yet")
    grim_runtime_ok = (not grim_required) or stored["grim"].get("healthy") is True
    stored["healthy"] = not (
        not grim_runtime_ok
        or
        (isinstance(stored.get("grim"), dict) and stored["grim"].get("healthy") is False)
        or stored.get("via_version", {}).get("warning")
        or stored.get("punishments", {}).get("error")
        or stored.get("anti_xray", {}).get("error")
    )
    stored["restart_required"] = any(stored.get(section, {}).get("restart_required", False) for section in ("anti_xray", "grim", "punishments"))
    return stored


def read_options_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}




def configure_connection_throttle(root, bedrock_enabled=False):
    root = Path(root)
    path = root / "bukkit.yml"
    data = safe_load_yaml(path)
    settings = data.setdefault("settings", {})
    if "connection-throttle" in settings:
        return {"changed": False, "reason": "explicit_value", "value": settings["connection-throttle"]}
    spigot = safe_load_yaml(root / "spigot.yml")
    paper = safe_load_yaml(root / "config/paper-global.yml")
    proxy = spigot.get("settings", {}).get("bungeecord", False) or paper.get("proxies", {}).get("velocity", {}).get("enabled", False)
    geyser = bool(plugin_service.inventory(root, "geyser-spigot"))
    if bedrock_enabled or proxy or geyser:
        return {"changed": False, "reason": "proxy_or_geyser_requires_explicit_configuration"}
    settings["connection-throttle"] = 4000
    atomic_write_text(path, dump_yaml(data))
    return {"changed": True, "value": 4000}


def harden_server_properties(path, options):
    """Fill absent keys only in the addon's runtime file; explicit values win."""
    path = Path(path).resolve()  # Preserve the add-on storage symlink.
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    existing = {}
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "!")):
            continue
        match = re.match(r"\s*([^\s=:]+)\s*[=:]\s*(.*?)\s*$", line)
        if match:
            existing[match[1]] = match[2]
    defaults = {"online-mode": str(options.get("online_mode", True)).lower(),
                "prevent-proxy-connections": "false", "network-compression-threshold": "256",
                "max-tick-time": "60000", "enable-command-block": str(options.get("enable_command_block", False)).lower(),
                "rate-limit": "0"}
    if not bool_option(options, "bedrock_enabled", False):
        defaults["enforce-secure-profile"] = "true"
    additions = {key: value for key, value in defaults.items() if key not in existing}
    if additions:
        atomic_write_text(path, text + ("\n" if text and not text.endswith("\n") else "") +
                          "".join(f"{key}={value}\n" for key, value in additions.items()))
    return {**defaults, **existing}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "status", "punishments", "save-punishments", "events", "clear-events"])
    parser.add_argument("--data-dir", default=os.environ.get("MC_DATA_DIR", "/media/minecraft-java"))
    parser.add_argument("--options-file", default=os.environ.get("OPTIONS_FILE", "/tmp/ha-minecraft-options.json"))
    parser.add_argument("--status-file", default=os.environ.get("MINECRAFT_SECURITY_STATUS_FILE", "/tmp/ha-minecraft-security-status.json"))
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--expected-sha", default="")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--runtime-summary", action="store_true")
    parser.add_argument("--controlled-start", action="store_true")
    args = parser.parse_args()
    options = read_options_json(args.options_file)
    options["_controlled_start"] = args.controlled_start
    paths = data_paths(args.data_dir)
    try:
        if args.action == "prepare":
            payload = prepare_security(options, paths)
        elif args.action == "status":
            payload = get_security_status(options, paths)
        elif args.action == "punishments":
            payload = load_punishments(paths)
        elif args.action == "save-punishments":
            raw = sys.stdin.read()
            payload = save_punishments(paths, raw, args.expected_sha or None, args.force)
        elif args.action == "events":
            payload = {"events": get_security_events(paths, args.limit)}
        else:
            if not args.force:
                raise RuntimeError("clear-events requires --force")
            atomic_write_text(paths["events"], "")
            payload = {"events": []}
        atomic_write_json(Path(args.status_file), payload)
        if args.runtime_summary:
            log_runtime_summary_if_changed(paths, payload)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except Exception as exc:
        payload = {"enabled": bool(options.get("security_enabled", True)), "state": "error", "error": str(exc)}
        atomic_write_json(Path(args.status_file), payload)
        log(f"ERROR: {exc}")
        return 1 if args.action in {"save-punishments"} else 0


if __name__ == "__main__":
    sys.exit(main())

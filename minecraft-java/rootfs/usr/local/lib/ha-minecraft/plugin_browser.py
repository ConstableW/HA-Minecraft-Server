#!/usr/bin/env python3
import html
import hmac
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error, request
from urllib.parse import parse_qs, quote, unquote, urlparse


# Load relative to this file, including when imported by file path by tools/tests.
_jar_spec = importlib.util.spec_from_file_location(
    "plugin_browser_jar", Path(__file__).with_name("plugin_browser_jar.py")
)
_jar_helpers = importlib.util.module_from_spec(_jar_spec)
_jar_spec.loader.exec_module(_jar_helpers)
_service_spec = importlib.util.spec_from_file_location(
    "plugin_browser_service", Path(__file__).with_name("plugin_service.py")
)
_plugin_service = importlib.util.module_from_spec(_service_spec)
_service_spec.loader.exec_module(_plugin_service)

# Preserve the existing public helper names for callers.
safe_plugin_name = _jar_helpers.safe_plugin_name
jar_plugin_descriptor = _jar_helpers.jar_plugin_descriptor
parse_multipart = _jar_helpers.parse_multipart


DATA_DIR = Path(os.environ.get("MINECRAFT_DATA_DIR", "/media/minecraft-java")).resolve()
SENSOR_MODULE = Path(os.environ.get("MINECRAFT_SENSOR_MODULE", "/usr/local/share/ha-minecraft/home-assistant/minecraft_server_sensor.py"))
OPTIONS_CONFIG_MODULE = Path(os.environ.get("MINECRAFT_OPTIONS_CONFIG_MODULE", "/usr/local/lib/ha-minecraft/options_config.py"))
SECURITY_MODULE = Path(os.environ.get("MINECRAFT_SECURITY_MODULE", "/usr/local/lib/ha-minecraft/security.py"))
WORLD_MANAGER_MODULE = Path(os.environ.get("MINECRAFT_WORLD_MANAGER_MODULE", "/usr/local/lib/ha-minecraft/world_manager.py"))
CHALLENGE_MODULE = Path(os.environ.get("MINECRAFT_CHALLENGE_MODULE", "/usr/local/lib/ha-minecraft/challenge_machine.py"))
PERMISSIONS_MODULE = Path(os.environ.get("MINECRAFT_PERMISSIONS_MODULE", "/usr/local/lib/ha-minecraft/permissions_manager.py"))
CHALLENGE_API_MODULE = Path(os.environ.get("MINECRAFT_CHALLENGE_API_MODULE", "/usr/local/lib/ha-minecraft/challenge_api.py"))
PLUGIN_PINS_MODULE = Path(os.environ.get("MINECRAFT_PLUGIN_PINS_MODULE", str(Path(__file__).with_name("plugin_pins.py"))))
COMMAND_DIR = Path(os.environ.get("MINECRAFT_COMMAND_DIR", "/tmp/ha-minecraft-commands"))
STATE_FILE = Path(os.environ.get("MINECRAFT_CONTROL_STATE_FILE", "/tmp/ha-minecraft-control-state"))
PENDING_SLOT_FILE = Path(os.environ.get("MINECRAFT_PENDING_SLOT_FILE", "/tmp/ha-minecraft-pending-slot"))
PLAYIT_STATE_FILE = Path(os.environ.get("MINECRAFT_PLAYIT_STATE_FILE", "/tmp/ha-minecraft-playit-state"))
PLAYIT_ADDRESS_FILE = Path(os.environ.get("MINECRAFT_PLAYIT_ADDRESS_FILE", "/tmp/ha-minecraft-playit-address"))
AUTO_REFRESH_DISABLED_FILE = Path(os.environ.get("MINECRAFT_AUTO_REFRESH_DISABLED_FILE", "/tmp/ha-minecraft-autorefresh-disabled-until"))
WORLD_ACTION_LOCK = Path(os.environ.get("MINECRAFT_WORLD_ACTION_LOCK", "/tmp/ha-minecraft-world-action.lock"))
OPTIONS_YAML = Path(os.environ.get("PERSISTENT_OPTIONS_YAML", str(DATA_DIR / "addon-options.yaml")))
RUNTIME_OPTIONS_YAML = Path(os.environ.get("RUNTIME_OPTIONS_YAML", "/ha-addon-config/options.yaml"))
EFFECTIVE_OPTIONS_FILE = Path(os.environ.get("EFFECTIVE_OPTIONS_FILE", "/tmp/ha-minecraft-options.json"))
SUPERVISOR_OPTIONS_FILE = Path(os.environ.get("SUPERVISOR_OPTIONS_FILE", "/data/options.json"))
OPTIONS_WRITE_LOCK = threading.Lock()
FOLDERS = {
    "plugins": DATA_DIR / "plugins",
    "mods": DATA_DIR / "mods",
}
DISABLED_PLUGINS_DIR = DATA_DIR / "plugins-disabled"
BACKUP_DIR = DATA_DIR / "backups"
MAX_UPLOAD_BYTES = int(os.environ.get("MINECRAFT_PLUGIN_UPLOAD_LIMIT", str(128 * 1024 * 1024)))
VALID_GAMEMODES = {"survival", "creative", "adventure", "spectator"}
QUICK_GIVE_ITEMS = (
    ("64 Steak", "minecraft:cooked_beef", 64),
    ("64 Fackeln", "minecraft:torch", 64),
    ("Iron Tools", "minecraft:iron_pickaxe", 1),
    ("Diamond Pickaxe", "minecraft:diamond_pickaxe", 1),
    ("32 Fireworks", "minecraft:firework_rocket", 32),
)
ADMIN_COOKIE_NAME = "minecraft_java_admin"
ADMIN_SESSION_SECONDS = 12 * 60 * 60
HA_ADMIN_HEADERS = (
    "X-Hass-Is-Admin",
    "X-Hass-User-Is-Admin",
    "X-Home-Assistant-Is-Admin",
    "X-Home-Assistant-User-Is-Admin",
    "X-Supervisor-Is-Admin",
)
HA_USER_HEADERS = (
    "X-Hass-User",
    "X-Hass-User-Name",
    "X-Hass-User-ID",
    "X-Hass-Username",
    "X-Hass-User-Email",
    "X-Home-Assistant-User",
    "X-Home-Assistant-User-Name",
    "X-Home-Assistant-User-ID",
    "X-Home-Assistant-Username",
    "X-Home-Assistant-User-Email",
    "X-Forwarded-User",
    "X-Forwarded-Username",
    "X-Forwarded-Preferred-Username",
    "X-Forwarded-Email",
    "X-Auth-Request-User",
    "X-Auth-Request-Preferred-Username",
    "X-Auth-Request-Email",
    "X-Authenticated-User",
    "X-Authenticated-Userid",
    "X-Remote-User",
    "Remote-User",
)
BOOL_FIELDS = {
    "server_autostart",
    "allow_create_worlds",
    "block_disruptive_actions_when_players_online",
    "enable_autopause",
    "bedrock_enabled",
    "security_enabled",
    "anti_xray_enabled",
    "anti_xray_manage_defaults",
    "anti_xray_manage_nether",
    "anti_xray_manage_end",
    "grim_enabled",
    "grim_auto_update",
    "grim_auto_compatible_beta",
    "grim_punishments_managed",
    "grim_public_alerts",
    "grim_kick_enabled",
    "grim_event_log_enabled",
    "xray_suspicion_enabled",
    "xray_suspicion_rcon_alerts",
    "xray_suspicion_rcon_save_before_scan",
    "plugins_enabled",
    "plugin_browser_enabled",
    "mqtt_enabled",
    "playit_enabled",
    "enable_rcon",
    "rcon_message_stop_announcement",
    "rcon_message_stop_save",
    "rcon_message_backup_save",
    "log_filter_console_noise",
    "enable_auto_backup",
    "backup_on_shutdown",
    "backup_on_world_switch",
    "backup_on_start",
}
INT_FIELDS = {
    "max_players",
    "idle_shutdown_minutes",
    "autopause_timeout_seconds",
    "bedrock_port",
    "anti_xray_engine_mode",
    "grim_public_alert_threshold",
    "grim_public_alert_interval",
    "grim_kick_threshold",
    "grim_event_log_max_entries",
    "xray_suspicion_alert_threshold",
    "xray_suspicion_window_minutes",
    "xray_suspicion_alert_cooldown_seconds",
    "rcon_alert_cooldown_seconds",
    "backup_min_interval_minutes",
    "backup_keep_last",
    "backup_interval_hours",
    "backup_retention_days",
    "mqtt_status_interval",
}
SECRET_FIELDS = {"ingress_admin_password", "rcon_password", "playit_secret"}
CONFIG_FORM_FIELDS = [
    "server_autostart",
    "server_type",
    "minecraft_version",
    "memory_initial",
    "memory_max",
    "server_name",
    "server_owner",
    "motd",
    "allow_create_worlds",
    "gamemode",
    "difficulty",
    "max_players",
    "block_disruptive_actions_when_players_online",
    "enable_autopause",
    "idle_shutdown_minutes",
    "bedrock_enabled",
    "bedrock_port",
    "security_enabled",
    "anti_xray_enabled",
    "anti_xray_engine_mode",
    "anti_xray_manage_defaults",
    "anti_xray_manage_nether",
    "anti_xray_manage_end",
    "grim_enabled",
    "grim_auto_update",
    "grim_auto_compatible_beta",
    "grim_update_channel",
    "grim_punishments_managed",
    "grim_public_alerts",
    "grim_public_alert_threshold",
    "grim_public_alert_interval",
    "grim_kick_enabled",
    "grim_kick_threshold",
    "grim_event_log_enabled",
    "grim_event_log_max_entries",
    "xray_suspicion_enabled",
    "xray_suspicion_alert_threshold",
    "xray_suspicion_window_minutes",
    "xray_suspicion_rcon_alerts",
    "xray_suspicion_alert_cooldown_seconds",
    "xray_suspicion_rcon_save_before_scan",
    "rcon_alert_target",
    "rcon_alert_players",
    "rcon_alert_min_severity",
    "rcon_alert_cooldown_seconds",
    "plugins_enabled",
    "plugin_browser_enabled",
    "mqtt_enabled",
    "mqtt_status_interval",
    "playit_enabled",
    "playit_secret",
    "playit_public_address",
    "enable_rcon",
    "rcon_password",
    "rcon_message_stop_announcement",
    "rcon_message_stop_save",
    "rcon_message_backup_save",
    "log_filter_console_noise",
    "enable_auto_backup",
    "backup_on_shutdown",
    "backup_on_world_switch",
    "backup_on_start",
    "backup_interval_hours",
    "backup_retention_days",
    "backup_min_interval_minutes",
    "backup_keep_last",
    "ingress_admin_password",
    "ingress_admin_users",
]


# The approved mockup lists 16 groups (4 + 4 + 4 + 2 + 2).
ADMIN_CONFIG_GROUPS = (
    ('Server', 'grunddaten', 'Grunddaten', (
        'server_name',
        'server_owner',
        'motd',
    )),
    ('Server', 'spiel', 'Spiel', (
        'gamemode',
        'difficulty',
        'max_players',
        'allow_create_worlds',
        'block_disruptive_actions_when_players_online',
    )),
    ('Server', 'software', 'Software & Speicher', (
        'server_type',
        'minecraft_version',
        'memory_initial',
        'memory_max',
    )),
    ('Server', 'autostart', 'Autostart & Autopause', (
        'server_autostart',
        'enable_autopause',
        'idle_shutdown_minutes',
    )),
    ('Netzwerk', 'bedrock', 'Bedrock / Geyser', (
        'bedrock_enabled',
        'bedrock_port',
    )),
    ('Netzwerk', 'playit', 'Playit-Tunnel', (
        'playit_enabled',
        'playit_secret',
        'playit_public_address',
    )),
    ('Netzwerk', 'mqtt', 'MQTT', (
        'mqtt_enabled',
        'mqtt_status_interval',
    )),
    ('Netzwerk', 'rcon', 'RCON', (
        'enable_rcon',
        'rcon_password',
        'rcon_message_stop_announcement',
        'rcon_message_stop_save',
        'rcon_message_backup_save',
        'log_filter_console_noise',
    )),
    ('Sicherheit', 'anti-xray', 'Anti-Xray', (
        'security_enabled',
        'anti_xray_enabled',
        'anti_xray_engine_mode',
        'anti_xray_manage_defaults',
        'anti_xray_manage_nether',
        'anti_xray_manage_end',
    )),
    ('Sicherheit', 'grim', 'Grim', (
        'grim_enabled',
        'grim_auto_update',
        'grim_auto_compatible_beta',
        'grim_update_channel',
        'grim_punishments_managed',
        'grim_public_alerts',
        'grim_public_alert_threshold',
        'grim_public_alert_interval',
        'grim_kick_enabled',
        'grim_kick_threshold',
        'grim_event_log_enabled',
        'grim_event_log_max_entries',
    )),
    ('Sicherheit', 'xray', 'X-Ray-Verdacht', (
        'xray_suspicion_enabled',
        'xray_suspicion_alert_threshold',
        'xray_suspicion_window_minutes',
        'xray_suspicion_rcon_alerts',
        'xray_suspicion_alert_cooldown_seconds',
        'xray_suspicion_rcon_save_before_scan',
    )),
    ('Sicherheit', 'alarm', 'Alarm-Ziele (RCON)', (
        'rcon_alert_target',
        'rcon_alert_players',
        'rcon_alert_min_severity',
        'rcon_alert_cooldown_seconds',
    )),
    ('Daten', 'backup-ausloeser', 'Backup-Auslöser', (
        'enable_auto_backup',
        'backup_on_start',
        'backup_on_shutdown',
        'backup_on_world_switch',
        'backup_interval_hours',
        'backup_min_interval_minutes',
    )),
    ('Daten', 'backup-aufbewahrung', 'Backup-Aufbewahrung', (
        'backup_retention_days',
        'backup_keep_last',
    )),
    ('Zugang', 'admin-zugang', 'Admin-Passwort & Nutzer', (
        'ingress_admin_password',
        'ingress_admin_users',
    )),
    ('Zugang', 'plugins-browser', 'Plugins & Browser', (
        'plugins_enabled',
        'plugin_browser_enabled',
    )),
)


def folder_key(value):
    return value if value in FOLDERS else "plugins"


def folder_dir(folder):
    return FOLDERS[folder_key(folder)].resolve()


def plugin_path(folder, name):
    safe_name = safe_plugin_name(name)
    if not safe_name:
        return None
    root = folder_dir(folder)
    path = (root / safe_name).resolve()
    if root not in path.parents:
        return None
    return path


def disable_plugin_jar(name):
    path = plugin_path("plugins", name)
    if not path or not path.is_file():
        raise ValueError("Plugin-JAR nicht gefunden.")
    plugin_id = _plugin_service.identity(path)
    if not plugin_id:
        raise ValueError("Plugin-Descriptor ungueltig.")
    _plugin_service.disable(DATA_DIR, plugin_id, user=True)
    return DISABLED_PLUGINS_DIR / path.name



def load_sensor_module():
    spec = importlib.util.spec_from_file_location("minecraft_server_sensor", SENSOR_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_options_config_module():
    spec = importlib.util.spec_from_file_location("options_config", OPTIONS_CONFIG_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_security_module():
    spec = importlib.util.spec_from_file_location("security", SECURITY_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_world_manager_module():
    spec = importlib.util.spec_from_file_location("world_manager", WORLD_MANAGER_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_challenge_module():
    spec = importlib.util.spec_from_file_location("challenge_machine", CHALLENGE_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_challenge_api_module():
    spec = importlib.util.spec_from_file_location("challenge_api", CHALLENGE_API_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_permissions_module():
    spec = importlib.util.spec_from_file_location("permissions_manager", PERMISSIONS_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_PLUGIN_PINS_CACHE = {}
_PLUGIN_PINS_LOCK = threading.Lock()


def load_plugin_pins_module():
    # Einmal laden: Sperren und Hintergrundpruefung im Modul muessen ueber Seitenaufrufe bestehen bleiben.
    with _PLUGIN_PINS_LOCK:
        if "module" not in _PLUGIN_PINS_CACHE:
            spec = importlib.util.spec_from_file_location("plugin_pins", PLUGIN_PINS_MODULE)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _PLUGIN_PINS_CACHE["module"] = module
    return _PLUGIN_PINS_CACHE["module"]


def load_options():
    module = load_options_config_module()
    options = module.PACKAGED_DEFAULTS.copy()
    persisted = module.read_yaml(OPTIONS_YAML)
    runtime = module.read_yaml(RUNTIME_OPTIONS_YAML)
    options.update({key: value for key, value in runtime.items() if value is not None})
    options.update({key: value for key, value in persisted.items() if value is not None})
    try:
        world_manager = load_world_manager_module()
        options = world_manager.reconcile_options(options, DATA_DIR)["options"]
    except Exception as exc:
        print(f"[plugin-browser] could not reconcile worlds for UI: {exc}", flush=True)
    return options


def prepare_options_file(writer, path, options):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    os.close(fd)
    temporary = Path(temporary)
    try:
        writer(temporary, options)
        if target.exists():
            os.chmod(temporary, target.stat().st_mode & 0o777)
        return temporary
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_options_file(writer, path, options):
    temporary = prepare_options_file(writer, path, options)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_options(options, *, raise_on_error=True):
    """Return local/supervisor results; legacy callers still raise on local failure."""
    # A failed request must not roll back files committed by another request.
    with OPTIONS_WRITE_LOCK:
        result = write_options_transaction(options)
    if not result["saved"] and raise_on_error:
        raise OSError(result["reason"])
    return result


def write_options_transaction(options):
    module = load_options_config_module()
    cleaned = {key: value for key, value in options.items() if value is not None}
    result = {
        "saved": False,
        "reason": "",
        "rollback_errors": [],
        "optional_errors": [],
        "supervisor": {"status": "not_attempted", "reason": "lokales Speichern fehlgeschlagen"},
    }
    targets = (
        (OPTIONS_YAML, module.write_yaml, True),
        (RUNTIME_OPTIONS_YAML, module.write_yaml, False),
        (EFFECTIVE_OPTIONS_FILE, module.write_json, True),
        (SUPERVISOR_OPTIONS_FILE, module.write_json, False),
    )
    staged, originals, replaced = {}, {}, []
    try:
        # No destination changes until every available target is serialized.
        for path, writer, required in targets:
            try:
                try:
                    originals[path] = path.read_bytes()
                except FileNotFoundError:
                    originals[path] = None
                staged[path] = prepare_options_file(writer, path, cleaned)
            except OSError as exc:
                if required:
                    raise
                result["optional_errors"].append(f"{path}: {exc}")
        for path, _, required in targets:
            if path not in staged:
                continue
            try:
                os.replace(staged[path], path)
                replaced.append(path)
            except OSError as exc:
                if required:
                    raise
                result["optional_errors"].append(f"{path}: {exc}")
    except Exception as exc:
        result["reason"] = str(exc)
        for path in reversed(replaced):
            try:
                if originals[path] is None:
                    path.unlink()
                else:
                    atomic_write_options_file(lambda target, data: target.write_bytes(data), path, originals[path])
            except OSError as rollback_exc:
                result["rollback_errors"].append(f"{path}: {rollback_exc}")
        if result["rollback_errors"]:
            result["reason"] += "; Wiederherstellung fehlgeschlagen: " + "; ".join(result["rollback_errors"])
        return result
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)
        for warning in result["optional_errors"]:
            print(f"[plugin-browser] optional options file not written: {warning}", flush=True)
    result["saved"] = True
    result["supervisor"] = update_supervisor_options(cleaned)
    return result


def acquire_world_action_lock():
    try:
        fd = os.open(WORLD_ACTION_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        return True
    except FileExistsError:
        try:
            if int(time.time() - WORLD_ACTION_LOCK.stat().st_mtime) > 300:
                WORLD_ACTION_LOCK.unlink()
                return acquire_world_action_lock()
        except OSError:
            pass
        return False


def release_world_action_lock():
    try:
        WORLD_ACTION_LOCK.unlink()
    except OSError:
        pass


def update_supervisor_options(options):
    token = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN")
    if not token:
        return {"status": "no_token", "reason": "kein Token vorhanden"}
    body = json.dumps({"options": options}, ensure_ascii=False).encode("utf-8")
    endpoints = [
        "http://supervisor/addons/self/options",
        "http://supervisor/addons/local_minecraft_java/options",
    ]
    failures = []
    for endpoint in endpoints:
        req = request.Request(
            endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=5) as response:
                if 200 <= response.status < 300:
                    print(f"[plugin-browser] updated supervisor options through {endpoint}", flush=True)
                    return {"status": "applied", "reason": ""}
                failures.append(f"HTTP {response.status}")
        except (OSError, error.URLError, error.HTTPError) as exc:
            print(f"[plugin-browser] supervisor options update failed at {endpoint}: {exc}", flush=True)
            failures.append(str(exc))
    return {"status": "unreachable", "reason": "; ".join(failures)}


def admin_save_message(result):
    if result["saved"]:
        saved = "Gespeichert."
    elif result["rollback_errors"]:
        saved = f"Nicht gespeichert – Wiederherstellung unvollständig: {result['reason']}."
    else:
        saved = f"Nicht gespeichert – nichts geändert: {result['reason']}."
    if result["optional_errors"]:
        saved += " Optionale Dateien nicht gespeichert: " + "; ".join(result["optional_errors"]) + "."
    supervisor = result["supervisor"]
    synced = "übernommen." if supervisor["status"] == "applied" else f"nicht übernommen: {supervisor['reason']}."
    restart = " Änderungen wirken beim nächsten Serverstart oder Neustart." if result["saved"] else ""
    return f"Speichern: {saved} Supervisor: {synced}{restart}"


def parse_urlencoded_form(handler):
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0:
        return {}
    if length > 1024 * 1024:
        handler.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        return None
    body = handler.rfile.read(length).decode("utf-8", errors="replace")
    return {key: values[-1] for key, values in parse_qs(body, keep_blank_values=True).items()}


def coerce_config_updates(form, current_options=None):
    updates = {}
    field_names = CONFIG_FORM_FIELDS
    if "config_keys" in form:
        requested = [item.strip() for item in str(form.get("config_keys") or "").split(",") if item.strip()]
        allowed = set(CONFIG_FORM_FIELDS)
        field_names = [item for item in requested if item in allowed]
    for key in field_names:
        # Do not normalize/clamp an unchanged stored value just because it was submitted.
        if current_options is not None and key not in BOOL_FIELDS and key in form and key in current_options:
            if str(form[key]) == str(current_options[key]):
                continue
        if key in BOOL_FIELDS:
            if key in form:
                updates[key] = str(form.get(key)).strip().lower() not in {"0", "false", "off", "no", ""}
            else:
                updates[key] = False
            continue
        if key not in form:
            continue
        if key in SECRET_FIELDS:
            if not str(form.get(key, "")).strip():
                continue
        raw_value = form.get(key, "")
        if key in INT_FIELDS:
            try:
                updates[key] = int(raw_value)
            except (TypeError, ValueError):
                updates[key] = 0
            continue
        updates[key] = str(raw_value).strip()

    if "server_type" in updates and updates.get("server_type") not in {"PAPER", "PURPUR", "VANILLA"}:
        updates["server_type"] = "PAPER"
    if "gamemode" in updates and updates.get("gamemode") not in {"survival", "creative", "adventure", "spectator"}:
        updates["gamemode"] = "survival"
    if "difficulty" in updates and updates.get("difficulty") not in {"peaceful", "easy", "normal", "hard"}:
        updates["difficulty"] = "normal"
    if "grim_update_channel" in updates and updates.get("grim_update_channel") not in {"stable", "beta"}:
        updates["grim_update_channel"] = "stable"
    if "max_players" in updates:
        updates["max_players"] = min(max(int(updates["max_players"]), 1), 100)
    if "idle_shutdown_minutes" in updates:
        updates["idle_shutdown_minutes"] = min(max(int(updates["idle_shutdown_minutes"]), 1), 1440)
    if "bedrock_port" in updates:
        updates["bedrock_port"] = min(max(int(updates["bedrock_port"]), 1), 65535)
    if "anti_xray_engine_mode" in updates:
        updates["anti_xray_engine_mode"] = min(max(int(updates["anti_xray_engine_mode"]), 1), 3)
    if "grim_public_alert_threshold" in updates:
        updates["grim_public_alert_threshold"] = max(int(updates["grim_public_alert_threshold"]), 1)
    if "grim_public_alert_interval" in updates:
        updates["grim_public_alert_interval"] = max(int(updates["grim_public_alert_interval"]), 1)
    if "grim_kick_threshold" in updates:
        updates["grim_kick_threshold"] = max(int(updates["grim_kick_threshold"]), 1)
    if "grim_event_log_max_entries" in updates:
        updates["grim_event_log_max_entries"] = min(max(int(updates["grim_event_log_max_entries"]), 50), 5000)
    if "xray_suspicion_alert_threshold" in updates:
        updates["xray_suspicion_alert_threshold"] = min(max(int(updates["xray_suspicion_alert_threshold"]), 10), 500)
    if "xray_suspicion_window_minutes" in updates:
        updates["xray_suspicion_window_minutes"] = min(max(int(updates["xray_suspicion_window_minutes"]), 5), 240)
    if "xray_suspicion_alert_cooldown_seconds" in updates:
        updates["xray_suspicion_alert_cooldown_seconds"] = min(max(int(updates["xray_suspicion_alert_cooldown_seconds"]), 30), 3600)
    if "backup_interval_hours" in updates:
        updates["backup_interval_hours"] = min(max(int(updates["backup_interval_hours"]), 1), 168)
    if "backup_retention_days" in updates:
        updates["backup_retention_days"] = min(max(int(updates["backup_retention_days"]), 1), 365)
    if "backup_min_interval_minutes" in updates:
        updates["backup_min_interval_minutes"] = min(max(int(updates["backup_min_interval_minutes"]), 0), 1440)
    if "backup_keep_last" in updates:
        updates["backup_keep_last"] = min(max(int(updates["backup_keep_last"]), 0), 500)
    if "mqtt_status_interval" in updates:
        updates["mqtt_status_interval"] = min(max(int(updates["mqtt_status_interval"]), 5), 3600)
    if current_options is not None:
        updates = {key: value for key, value in updates.items() if key not in current_options or value != current_options[key]}
    return updates


def admin_password(options):
    return str(options.get("ingress_admin_password") or "")


def admin_user_allowlist(options):
    raw = str(options.get("ingress_admin_users") or "")
    entries = re.split(r"[\n,]+", raw)
    return {entry.strip().lower() for entry in entries if entry.strip()}


def cookie_values(header):
    values = {}
    for part in str(header or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.strip().split("=", 1)
        values[key] = value
    return values


def admin_signature(password, timestamp, nonce):
    payload = f"{timestamp}:{nonce}".encode("utf-8")
    return hmac.new(password.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def make_admin_cookie(password):
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(12)
    signature = admin_signature(password, timestamp, nonce)
    return f"{timestamp}:{nonce}:{signature}"


def valid_admin_cookie(password, value):
    if not password or not value:
        return False
    parts = value.split(":", 2)
    if len(parts) != 3:
        return False
    timestamp, nonce, signature = parts
    try:
        age = time.time() - int(timestamp)
    except ValueError:
        return False
    if age < 0 or age > ADMIN_SESSION_SECONDS:
        return False
    expected = admin_signature(password, timestamp, nonce)
    return hmac.compare_digest(expected, signature)


def set_cookie_header(value, max_age=ADMIN_SESSION_SECONDS):
    return f"{ADMIN_COOKIE_NAME}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax"


def truthy_header(value):
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "admin"}


def forwarded_user_values(headers):
    values = []
    seen = set()
    for header in HA_USER_HEADERS:
        value = str(headers.get(header) or "").strip()
        if not value:
            continue
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        values.append((header, value))
    return values


def forwarded_user_summary(headers):
    values = forwarded_user_values(headers)
    if not values:
        return "keiner"
    return ", ".join(f"{name}={value}" for name, value in values)


def matching_admin_user(headers, options):
    allowed = admin_user_allowlist(options)
    if not allowed:
        return ""
    for _header, value in forwarded_user_values(headers):
        if value and value.lower() in allowed:
            return value
    return ""


def safe_player_name(name):
    name = str(name or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_.]{1,32}", name):
        return name
    return ""


def safe_item_id(value):
    item = str(value or "").strip().lower()
    if not item:
        return ""
    if ":" not in item:
        item = f"minecraft:{item}"
    if re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", item):
        return item
    return ""


def safe_amount(value, default=1, maximum=2304):
    try:
        amount = int(str(value or "").strip())
    except ValueError:
        amount = default
    return min(max(amount, 1), maximum)


def safe_broadcast_message(value):
    message = re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()
    return message[:160]


def rcon_settings(options):
    enabled = bool(options.get("enable_rcon"))
    password = str(options.get("rcon_password") or "")
    port = int(options.get("rcon_port") or 25575)
    return enabled, password, port


def rcon_available(options):
    enabled, password, _port = rcon_settings(options)
    return enabled and bool(password)


def rcon_command(options, command, timeout=5):
    enabled, password, port = rcon_settings(options)
    if not enabled:
        raise RuntimeError("RCON ist deaktiviert.")
    if not password:
        raise RuntimeError("RCON-Passwort fehlt.")
    result = subprocess.run(
        ["rcon-cli", "--host", "127.0.0.1", "--port", str(port), "--password", password, command],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    output = (result.stdout or result.stderr or "").strip()
    if result.returncode != 0:
        raise RuntimeError(output or "RCON-Befehl fehlgeschlagen.")
    return output


def parse_rcon_list(output):
    if ":" not in output:
        return []
    names = output.split(":", 1)[1].strip()
    if not names:
        return []
    return [name for name in (safe_player_name(part) for part in names.split(",")) if name]


def online_players(options, log_errors=False):
    if not rcon_available(options):
        return []
    try:
        return parse_rcon_list(rcon_command(options, "list"))
    except Exception as exc:
        if log_errors:
            print(f"[plugin-browser] could not read online players through rcon: {exc}", flush=True)
        return []


def banned_players():
    path = DATA_DIR / "banned-players.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    names = []
    for entry in data:
        if isinstance(entry, dict):
            name = safe_player_name(entry.get("name"))
            if name:
                names.append(name)
    return sorted(set(names), key=str.lower)


def op_players():
    path = DATA_DIR / "ops.json"
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(data, list):
        return set()
    names = set()
    for entry in data:
        if isinstance(entry, dict):
            name = safe_player_name(entry.get("name"))
            if name:
                names.add(name.lower())
    return names


def read_pending_slot():
    try:
        slot = PENDING_SLOT_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return slot


def write_pending_slot(slot):
    slot = str(slot or "").strip()
    if not slot:
        return
    PENDING_SLOT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PENDING_SLOT_FILE.with_name(f".{PENDING_SLOT_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(slot, encoding="utf-8")
    tmp.replace(PENDING_SLOT_FILE)


def clear_pending_slot():
    try:
        PENDING_SLOT_FILE.unlink()
    except OSError:
        pass


def status_payload():
    try:
        module = load_sensor_module()
        world_manager = load_world_manager_module()
        config_path, config = module.first_config()
        control_state = read_control_state()
        resolved_world = world_manager.resolve(config, DATA_DIR)
        active_world_id = str(resolved_world.get("id") or config.get("active_world") or resolved_world.get("folder") or "world")
        active_world = resolved_world.get("folder") or module.resolve_active_world(config)
        world_health = world_manager.list_world_health(config, DATA_DIR)
        data = {
            "online": False,
            "control_state": control_state,
            "playit_state": read_playit_state(),
            "playit_address": read_playit_address(),
            "active_slot": active_world_id,
            "active_world_id": active_world_id,
            "active_world_source": resolved_world.get("source", "dynamic"),
            "active_world": active_world,
            "active_server_name": resolved_world.get("display_name") or config.get("server_name", ""),
            "active_owner": resolved_world.get("owner") or config.get("server_owner", ""),
            "world_count": len(world_health),
            "worlds_dynamic": world_health,
            "plugin_count": module.directory_count(DATA_DIR / "plugins", "*.jar"),
            "mod_count": module.directory_count(DATA_DIR / "mods", "*.jar"),
            "server_type": config.get("server_type", ""),
            "configured_version": config.get("minecraft_version", ""),
            "config_path": str(config_path) if config_path else "not found",
        }
        data.update(module.backup_stats())
        try:
            port = int(config.get("server_port") or os.environ.get("MINECRAFT_PORT", 25565))
            data.update(module.minecraft_status("127.0.0.1", port))
        except Exception as exc:
            data["error"] = str(exc)
        if hasattr(module, "read_bedrock_status"):
            data.update(module.read_bedrock_status(config))
        try:
            security = load_security_module()
            data["security"] = security.get_security_status(config, security.data_paths(DATA_DIR))
        except Exception as exc:
            data["security"] = {"enabled": bool(config.get("security_enabled", True)), "healthy": False, "warnings": [], "error": str(exc)}
        if data.get("online") and getattr(module, "player_model", None):
            data.update(module.player_model.load_players(module.DATA_DIR, config, data.get("player_sample", "")))
        pending_slot = read_pending_slot()
        if pending_slot:
            if pending_slot == data.get("active_world_id") or pending_slot.lower() == str(data.get("active_world") or "").lower():
                clear_pending_slot()
            else:
                data["pending_slot"] = pending_slot
                pending_entry = world_manager.find_world(config, DATA_DIR, pending_slot)
                if pending_entry:
                    data["active_world_id"] = pending_entry.get("id")
                    data["active_world"] = pending_entry.get("folder")
                    data["active_server_name"] = pending_entry.get("display_name")
                    data["active_owner"] = pending_entry.get("owner", "")
        if data.get("online"):
            data["control_state"] = "running"
        return data
    except Exception as exc:
        return {"online": False, "control_state": read_control_state(), "playit_state": read_playit_state(), "playit_address": read_playit_address(), "error": str(exc), "players_online": 0, "players_max": 0}


def read_json_file(path, default):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data
    except (OSError, json.JSONDecodeError):
        return default


def format_duration_ticks(ticks):
    seconds = int(ticks or 0) // 20
    hours, remainder = divmod(seconds, 3600)
    minutes = remainder // 60
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def stats_dirs_for_players(data_dir):
    root = Path(data_dir)
    candidates = [root / "stats", root / "players" / "stats"]
    try:
        for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
            if child.is_dir():
                candidates.append(child / "stats")
                candidates.append(child / "players" / "stats")
    except OSError:
        pass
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


def mined_stats_from_file(path):
    data = read_json_file(path, {})
    stats = data.get("stats") if isinstance(data, dict) else {}
    if not isinstance(stats, dict):
        return {}, 0
    mined = stats.get("minecraft:mined") or stats.get("minecraft:mine_block") or {}
    custom = stats.get("minecraft:custom") or {}
    play_time = 0
    if isinstance(custom, dict):
        play_time = int(custom.get("minecraft:play_time") or custom.get("minecraft:total_world_time") or 0)
    return mined if isinstance(mined, dict) else {}, play_time


def parse_latest_player_log():
    latest = DATA_DIR / "logs" / "latest.log"
    if not latest.is_file():
        return {}
    try:
        with latest.open("rb") as handle:
            if latest.stat().st_size > 700_000:
                handle.seek(-700_000, os.SEEK_END)
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return {}
    info = {}
    join_patterns = [
        re.compile(r"\]: (?P<player>[A-Za-z0-9_.]{1,32}) joined the game"),
        re.compile(r"\]: (?P<player>[A-Za-z0-9_.]{1,32})\[/[^\]]+\] logged in"),
    ]
    client_patterns = [
        re.compile(r"\[ViaVersion\].*?(?P<player>[A-Za-z0-9_.]{1,32}).*?(?:client|protocol).*?(?P<version>\d+(?:\.\d+){0,2}|protocol\s*\d+)", re.IGNORECASE),
        re.compile(r"(?P<player>[A-Za-z0-9_.]{1,32}).*?(?:joined|connected).*?(?:client|version|protocol).*?(?P<version>\d+(?:\.\d+){0,2}|protocol\s*\d+)", re.IGNORECASE),
    ]
    for line in text.splitlines():
        for pattern in join_patterns:
            match = pattern.search(line)
            if match:
                player = match.group("player")
                info.setdefault(player, {})["last_logon"] = line[:10] if re.match(r"\[\d\d:\d\d:\d\d", line) else "im latest.log"
        for pattern in client_patterns:
            match = pattern.search(line)
            if match:
                player = match.group("player")
                info.setdefault(player, {})["client"] = match.group("version")
    return info


def player_intelligence(status, options):
    online_names = {str(player.get("server_name") or player.get("name") or "") for player in status.get("players") or [] if isinstance(player, dict)}
    banned = {
        str(item.get("name") or "")
        for item in read_json_file(DATA_DIR / "banned-players.json", [])
        if isinstance(item, dict) and item.get("name")
    }
    security = load_security_module()
    paths = security.data_paths(DATA_DIR)
    uuid_names = security.player_names_by_uuid(paths)
    events = security.get_security_events(paths, limit=5000)
    xray_state = security.read_xray_state(paths)
    grim_state = security.read_grim_state(paths)
    overview = security.security_overview_status(options, paths)
    overview_by_player = {str(item.get("player") or ""): item for item in overview.get("players") or [] if isinstance(item, dict)}
    log_info = parse_latest_player_log()
    players = {}

    def ensure(name, uuid_value=""):
        safe = str(name or "").strip()
        if not safe:
            return None
        entry = players.setdefault(
            safe,
            {
                "name": safe,
                "uuid": uuid_value,
                "status": "offline",
                "last_logon": "",
                "client": "",
                "play_time_ticks": 0,
                "mined": {},
                "mined_total": 0,
                "events": [],
                "checks": {},
                "current_security_score": 0,
                "max_security_score": 0,
                "xray_score_current": 0,
                "xray_score_max": 0,
                "grim_score_current": 0,
                "grim_score_max": 0,
                "last_security_event": {},
                "last_grim_event": {},
                "last_xray_event": {},
                "last_combination": {},
            },
        )
        if uuid_value and not entry.get("uuid"):
            entry["uuid"] = uuid_value
        return entry

    for item in read_json_file(DATA_DIR / "usercache.json", []):
        if isinstance(item, dict):
            entry = ensure(item.get("name"), item.get("uuid", ""))
            if entry and item.get("expiresOn"):
                entry["last_logon"] = str(item.get("expiresOn"))
    for name in online_names:
        entry = ensure(name)
        if entry:
            entry["status"] = "online"
    for name in banned:
        entry = ensure(name)
        if entry:
            entry["status"] = "banned" if entry.get("status") != "online" else "online/banned"

    for stats_dir in stats_dirs_for_players(DATA_DIR):
        for stat_file in sorted(stats_dir.glob("*.json"), key=lambda item: item.name.lower()):
            uuid_key = stat_file.stem.lower()
            name = uuid_names.get(uuid_key) or uuid_names.get(uuid_key.replace("-", "")) or uuid_key[:12]
            entry = ensure(name, uuid_key)
            if not entry:
                continue
            mined, play_time = mined_stats_from_file(stat_file)
            entry["play_time_ticks"] += play_time
            for block, count in mined.items():
                try:
                    entry["mined"][block] = entry["mined"].get(block, 0) + int(count)
                except (TypeError, ValueError):
                    continue

    max_score_resets = xray_state.get("max_score_resets") if isinstance(xray_state.get("max_score_resets"), dict) else {}
    for event in events:
        player = str(event.get("player") or "").strip()
        if not player:
            continue
        entry = ensure(player)
        if not entry:
            continue
        event_epoch = 0.0
        try:
            event_epoch = time.mktime(time.strptime(str(event.get("timestamp") or ""), "%Y-%m-%dT%H:%M:%SZ"))
        except (TypeError, ValueError):
            pass
        score = int(event.get("violation_level") or 0)
        if event_epoch >= float(max_score_resets.get(player) or 0):
            entry["max_security_score"] = max(entry["max_security_score"], score)
        check = str(event.get("check") or event.get("category") or "Unbekannt")
        entry["checks"][check] = entry["checks"].get(check, 0) + 1
        if len(entry["events"]) < 20:
            entry["events"].append(event)

    for name, payload in (xray_state.get("players") or {}).items():
        if not isinstance(payload, dict):
            continue
        entry = ensure(name)
        if entry:
            current_score = int(payload.get("score") or 0)
            entry["current_security_score"] = current_score
            last_seen_epoch = 0.0
            try:
                last_seen_epoch = time.mktime(time.strptime(str(payload.get("last_seen") or ""), "%Y-%m-%dT%H:%M:%SZ"))
            except (TypeError, ValueError):
                last_seen_epoch = float(payload.get("last_alert") or 0)
            if last_seen_epoch >= float(max_score_resets.get(name) or 0):
                entry["max_security_score"] = max(entry["max_security_score"], current_score)

    for name, payload in overview_by_player.items():
        entry = ensure(name, payload.get("uuid", ""))
        if not entry:
            continue
        entry["current_security_score"] = int(payload.get("security_score_current") or entry.get("current_security_score") or 0)
        entry["max_security_score"] = int(payload.get("security_score_max") or entry.get("max_security_score") or 0)
        entry["xray_score_current"] = int(payload.get("xray_score_current") or 0)
        entry["xray_score_max"] = int(payload.get("xray_score_max") or 0)
        entry["grim_score_current"] = int(payload.get("grim_score_current") or 0)
        entry["grim_score_max"] = int(payload.get("grim_score_max") or 0)
        entry["last_security_event"] = payload.get("last_security_event") or {}
        entry["last_grim_event"] = payload.get("last_grim_event") or {}
        entry["last_xray_event"] = payload.get("last_xray_event") or {}

    for payload in (grim_state.get("players") or {}).values():
        if not isinstance(payload, dict):
            continue
        entry = ensure(payload.get("player"), payload.get("uuid", ""))
        if entry:
            entry["last_combination"] = payload.get("last_combination") or entry.get("last_combination") or {}

    for name, info in log_info.items():
        entry = ensure(name)
        if entry:
            entry["last_logon"] = info.get("last_logon") or entry.get("last_logon")
            entry["client"] = info.get("client") or entry.get("client")

    for entry in players.values():
        entry["mined_total"] = sum(int(value or 0) for value in entry["mined"].values())
        entry["top_mined"] = sorted(entry["mined"].items(), key=lambda item: int(item[1] or 0), reverse=True)[:12]
        entry["top_checks"] = sorted(entry["checks"].items(), key=lambda item: int(item[1] or 0), reverse=True)[:8]
        entry["play_time"] = format_duration_ticks(entry["play_time_ticks"])
    return sorted(players.values(), key=lambda item: (item["status"] != "online", item["status"] != "banned", item["name"].lower()))


def sorted_player_intelligence(status, options, sort_key="name", direction="asc"):
    players = player_intelligence(status, options)
    reverse = str(direction).lower() == "desc"
    key = str(sort_key or "name").lower()
    sorters = {
        "name": lambda item: item.get("name", "").lower(),
        "status": lambda item: item.get("status", ""),
        "last_logon": lambda item: item.get("last_logon", ""),
        "online_time": lambda item: int(item.get("play_time_ticks") or 0),
        "current_score": lambda item: int(item.get("current_security_score") or 0),
        "max_score": lambda item: int(item.get("max_security_score") or 0),
        "mined": lambda item: int(item.get("mined_total") or 0),
    }
    return sorted(players, key=sorters.get(key, sorters["name"]), reverse=reverse)


def challenge_known_accounts(status, options):
    accounts = []
    seen = set()
    for player in sorted_player_intelligence(status, options):
        name = str(player.get("name") or "").strip()
        if not name:
            continue
        platform = "bedrock" if name.startswith(".") else "java"
        account = {
            "platform": platform,
            "uuid": str(player.get("uuid") or ""),
            "name": name,
            "display_name": name,
            "server_name": name,
            "last_logon": str(player.get("last_logon") or ""),
            "status": str(player.get("status") or "offline"),
            "client": str(player.get("client") or ""),
        }
        key = f"{account['platform']}:{account['uuid'] or 'name:' + account['name'].lower()}"
        if key not in seen:
            seen.add(key)
            accounts.append(account)
    for player in status_players(status):
        name = str(player.get("server_name") or player.get("name") or player.get("display_name") or "").strip()
        if not name:
            continue
        platform = str(player.get("platform") or ("bedrock" if name.startswith(".") else "java"))
        account = {
            "platform": platform,
            "uuid": str(player.get("uuid") or ""),
            "name": name,
            "display_name": str(player.get("display_name") or name),
            "server_name": name,
            "status": "online",
            "client": str(player.get("client") or ""),
        }
        key = f"{account['platform']}:{account['uuid'] or 'name:' + account['name'].lower()}"
        if key not in seen:
            seen.add(key)
            accounts.append(account)
    return accounts


def challenge_overview(status, options):
    challenge = load_challenge_module()
    paths = challenge.data_paths(DATA_DIR)
    worlds = status.get("worlds_dynamic") or []
    return challenge.overview(paths, challenge_known_accounts(status, options), worlds)


def read_control_state():
    try:
        state = STATE_FILE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return ""
    return state if state in {"starting", "running", "stopping", "stopped"} else ""


def write_control_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(f".{STATE_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(state, encoding="utf-8")
    tmp.replace(STATE_FILE)


def read_playit_state():
    try:
        state = PLAYIT_STATE_FILE.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return ""
    return state if state in {"disabled", "starting", "running", "stopping", "stopped", "error"} else ""


def read_playit_address():
    try:
        return PLAYIT_ADDRESS_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_playit_state(state):
    PLAYIT_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PLAYIT_STATE_FILE.with_name(f".{PLAYIT_STATE_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(state, encoding="utf-8")
    tmp.replace(PLAYIT_STATE_FILE)


def read_autorefresh_disabled_until(control_state=""):
    if control_state == "starting":
        clear_autorefresh_disabled()
        return 0
    try:
        until = int(AUTO_REFRESH_DISABLED_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0
    if until <= int(time.time()):
        clear_autorefresh_disabled()
        return 0
    return until


def write_autorefresh_disabled(seconds=300):
    AUTO_REFRESH_DISABLED_FILE.parent.mkdir(parents=True, exist_ok=True)
    until = int(time.time()) + int(seconds)
    tmp = AUTO_REFRESH_DISABLED_FILE.with_name(f".{AUTO_REFRESH_DISABLED_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(str(until), encoding="utf-8")
    tmp.replace(AUTO_REFRESH_DISABLED_FILE)
    return until


def clear_autorefresh_disabled():
    try:
        AUTO_REFRESH_DISABLED_FILE.unlink()
    except OSError:
        pass


def enqueue_command(action, **payload):
    COMMAND_DIR.mkdir(parents=True, exist_ok=True)
    command = {"action": action, **payload, "created_at": int(time.time() * 1000)}
    name = f"command-{command['created_at']}-{os.getpid()}-{secrets.token_hex(8)}.json"
    tmp_path = COMMAND_DIR / f".{name}.tmp"
    final_path = COMMAND_DIR / name
    tmp_path.write_text(json.dumps(command, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(final_path)


def safe_backup_name(name):
    name = Path(str(name or "")).name.strip()
    if re.fullmatch(r"minecraft-[A-Za-z0-9T._-]+\.tar\.gz", name):
        return name
    return ""


def backup_path(name):
    safe_name = safe_backup_name(name)
    if not safe_name:
        return None
    path = (BACKUP_DIR / safe_name).resolve()
    if path.parent != BACKUP_DIR.resolve():
        return None
    return path


def backup_sidecar(path, suffix):
    return path.with_name(path.name + suffix)


def read_backup_metadata(path):
    data = read_json_file(backup_sidecar(path, ".json"), {})
    return data if isinstance(data, dict) else {}


def write_backup_metadata(path, payload):
    tmp = backup_sidecar(path, f".json.{os.getpid()}.tmp")
    final = backup_sidecar(path, ".json")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(final)


def list_backups():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backups = []
    for path in sorted(BACKUP_DIR.glob("minecraft-*.tar.gz"), key=lambda item: item.name.lower(), reverse=True):
        if not path.is_file():
            continue
        stat = path.stat()
        metadata = read_backup_metadata(path)
        backups.append(
            {
                "name": path.name,
                "size_mb": round(stat.st_size / 1024 / 1024, 1),
                "mtime": int(stat.st_mtime),
                "persistent": backup_sidecar(path, ".persistent").exists(),
                "world": str(metadata.get("world") or infer_backup_world(path.name)),
                "slot": str(metadata.get("slot") or ""),
                "reason": str(metadata.get("reason") or infer_backup_reason(path.name)),
            }
        )
    return backups


def infer_backup_reason(name):
    match = re.match(r"^minecraft-[^.]+\.([A-Za-z0-9_.-]+)\.tar\.gz$", name)
    return match.group(1) if match else ""


def infer_backup_world(name):
    reason = infer_backup_reason(name)
    if reason.startswith("manual-"):
        return reason[7:]
    return ""


def set_backup_persistent(name, enabled=True):
    path = backup_path(name)
    if not path or not path.is_file():
        raise ValueError("Backup nicht gefunden.")
    marker = backup_sidecar(path, ".persistent")
    if enabled:
        marker.write_text(str(int(time.time())), encoding="utf-8")
    else:
        try:
            marker.unlink()
        except OSError:
            pass


def delete_backup(name):
    path = backup_path(name)
    if not path or not path.is_file():
        raise ValueError("Backup nicht gefunden.")
    path.unlink()
    for suffix in (".persistent", ".json"):
        try:
            backup_sidecar(path, suffix).unlink()
        except OSError:
            pass


def field_value(options, key):
    return html.escape(str(options.get(key, "")))


def text_input(options, key, label, input_type="text"):
    return (
        f"<label><span>{html.escape(label)}</span>"
        f"<input type='{input_type}' name='{key}' value='{field_value(options, key)}'></label>"
    )


def password_input(name, label, placeholder=""):
    return (
        f"<label><span>{html.escape(label)}</span>"
        f"<input type='password' name='{name}' value='' placeholder='{html.escape(placeholder)}'></label>"
    )


def checkbox_input(options, key, label):
    checked = " checked" if bool(options.get(key)) else ""
    return f"<label class='check'><input type='checkbox' name='{key}'{checked}><span>{html.escape(label)}</span></label>"


def bool_select_input(options, key, label):
    current = bool(options.get(key))
    off_selected = "" if current else " selected"
    on_selected = " selected" if current else ""
    return (
        f"<label><span>{html.escape(label)}</span><select name='{key}'>"
        f"<option value='true'{on_selected}>Aktiv</option>"
        f"<option value='false'{off_selected}>Aus</option>"
        "</select></label>"
    )


def select_input(options, key, label, values):
    current = str(options.get(key, ""))
    items = []
    for value in values:
        selected = " selected" if str(value) == current else ""
        items.append(f"<option value='{html.escape(value)}'{selected}>{html.escape(value)}</option>")
    return f"<label><span>{html.escape(label)}</span><select name='{key}'>{''.join(items)}</select></label>"


def render_worlds_panel(options, status, is_admin=False):
    worlds = status.get("worlds_dynamic") or []
    active_id = str(status.get("active_world_id") or options.get("active_world") or "")
    total_size_mb = round(sum(float(item.get("size_mb") or 0) for item in worlds), 1)
    latest_backup = html.escape(str(status.get("latest_backup") or "keins"))
    health = "OK"
    if any(str(item.get("status")) in {"Missing", "Fehlerhaft", "Versionskonflikt", "Restore ausstehend"} for item in worlds):
        health = "Warnung"
    rows = []
    cards = []
    for item in worlds:
        world_id = str(item.get("id") or "")
        folder = str(item.get("folder") or "")
        display = str(item.get("display_name") or folder or world_id)
        status_text = str(item.get("status") or "")
        status_class = "good" if status_text in {"Aktiv", "Verfuegbar"} else ("warning" if status_text == "Archiviert" else "bad")
        quoted = quote(world_id)
        actions = ""
        if is_admin:
            if status_text not in {"Aktiv", "Missing", "Fehlerhaft"} and not bool(item.get("archived")):
                actions += (
                    f"<form method='post' action='./world_action?action=activate&world={quoted}'>"
                    "<button type='submit'>Aktivieren</button></form>"
                )
            if bool(item.get("archived")):
                actions += (
                    f"<form method='post' action='./world_action?action=unarchive&world={quoted}'>"
                    "<button type='submit'>Reaktivieren</button></form>"
                )
            elif status_text != "Aktiv":
                actions += (
                    f"<form method='post' action='./world_action?action=archive&world={quoted}' onsubmit=\"return confirm('Welt archivieren?')\">"
                    "<button class='warning' type='submit'>Archivieren</button></form>"
                )
            if status_text != "Aktiv":
                actions += (
                    f"<form method='post' action='./world_action?action=delete&world={quoted}' onsubmit=\"return confirm('Welt in den Papierkorb verschieben?')\">"
                    "<button class='danger' type='submit'>Papierkorb</button></form>"
                )
            actions += (
                f"<form method='post' action='./world_action?action=backup&world={quoted}'>"
                "<button type='submit'>Backup</button></form>"
            )
        common = (
            f"<td><span class='{status_class}'>{html.escape(status_text)}</span></td>"
            f"<td>{html.escape(display)}</td>"
            f"<td><code>{html.escape(folder)}</code></td>"
            f"<td>{html.escape(str(item.get('owner') or '-'))}</td>"
            f"<td>{float(item.get('size_mb') or 0):.1f} MB</td>"
            f"<td>{'Ja' if item.get('nether') else 'Nein'}</td>"
            f"<td>{'Ja' if item.get('end') else 'Nein'}</td>"
            f"<td>{html.escape(str(item.get('player_count') or 0))}</td>"
            f"<td>{html.escape(str(item.get('last_started') or '-'))}</td>"
            f"<td>{html.escape(str(item.get('last_backup') or '-'))}</td>"
        )
        rows.append(f"<tr>{common}<td>{actions}</td></tr>")
        cards.append(
            f"""
      <div class="world-card">
        <div class="player-head">
          <div><h3>{html.escape(display)}</h3><div><code>{html.escape(folder)}</code></div></div>
          <span class="badge {status_class}">{html.escape(status_text)}</span>
        </div>
        <div class="grid">
          <div class="metric"><div class="label">Owner</div><div class="value">{html.escape(str(item.get('owner') or '-'))}</div></div>
          <div class="metric"><div class="label">Groesse</div><div class="value">{float(item.get('size_mb') or 0):.1f} MB</div></div>
          <div class="metric"><div class="label">Spieler</div><div class="value">{html.escape(str(item.get('player_count') or 0))}</div></div>
          <div class="metric"><div class="label">Dimensionen</div><div class="value">N {'Ja' if item.get('nether') else 'Nein'} / E {'Ja' if item.get('end') else 'Nein'}</div></div>
        </div>
        <div class="hint">Letzter Start: {html.escape(str(item.get('last_started') or '-'))} · Backup: {html.escape(str(item.get('last_backup') or '-'))}</div>
        <div class="button-row">{actions}</div>
      </div>"""
        )
    table = "\n".join(rows) or "<tr><td colspan='11' class='empty'>Keine Welten erkannt.</td></tr>"
    cards_html = "\n".join(cards) or "<div class='empty'>Keine Welten erkannt.</div>"
    disabled = "" if is_admin else " disabled"
    admin_tools = ""
    if is_admin:
        admin_tools = f"""
  <div class="panel">
    <h2>Adminaktionen</h2>
    <div class="button-row">
      <form method="post" action="./world_action?action=scan"><button type="submit">Welten scannen</button></form>
      <form method="post" action="./world_action?action=export"><select name="world">{''.join(f"<option value='{html.escape(str(item.get('id')))}'>{html.escape(str(item.get('display_name') or item.get('folder')))}</option>" for item in worlds)}</select><button type="submit">Export</button></form>
    </div>
    <form method="post" action="./world_action?action=create" class="config-form">
      <h3>Neue Welt registrieren</h3>
      <div class="form-grid">
        <label><span>Anzeigename</span><input name="display_name" required></label>
        <label><span>Ordnername</span><input name="folder" required></label>
        <label><span>Owner</span><input name="owner"></label>
      </div>
      <div class="checks">
        <label class="check"><input type="checkbox" name="activate"><span>Sofort aktivieren</span></label>
      </div>
      <p class="hint">Registriert eine neue Welt in der dynamischen Liste. Wenn der Ordner noch fehlt und Welt-Erstellung erlaubt ist, legt Minecraft ihn beim Start an.</p>
      <button type="submit"{disabled}>Welt registrieren</button>
    </form>
  </div>"""
    return f"""
  <h1>Welten</h1>
  <div class="panel">
    <div class="grid">
      <div class="metric"><div class="label">Aktive Welt</div><div class="value">{html.escape(str(status.get('active_world') or '-'))}</div></div>
      <div class="metric"><div class="label">Welten</div><div class="value">{len(worlds)}</div></div>
      <div class="metric"><div class="label">Letzte Sicherung</div><div class="value">{latest_backup}</div></div>
      <div class="metric"><div class="label">Gesamtgroesse</div><div class="value">{total_size_mb:.1f} MB</div></div>
      <div class="metric"><div class="label">Health</div><div class="value {'good' if health == 'OK' else 'warning'}">{health}</div></div>
    </div>
  </div>
  <div class="panel desktop-worlds">
    <table>
      <thead><tr><th>Status</th><th>Name</th><th>Ordner</th><th>Owner</th><th>Groesse</th><th>Nether</th><th>End</th><th>Spieler</th><th>Letzter Start</th><th>Letztes Backup</th><th>Aktionen</th></tr></thead>
      <tbody>{table}</tbody>
    </table>
  </div>
  <div class="mobile-worlds">{cards_html}</div>
  {admin_tools}"""


def render_config_panel(options, admin_gate=""):
    fields = {
        'server_name': text_input(options, "server_name", "Fallback Servername"),
        'server_owner': text_input(options, "server_owner", "Fallback OP / Owner"),
        'motd': text_input(options, "motd", "MOTD"),
        'gamemode': select_input(options, "gamemode", "Gamemode", ["survival", "creative", "adventure", "spectator"]),
        'difficulty': select_input(options, "difficulty", "Difficulty", ["peaceful", "easy", "normal", "hard"]),
        'max_players': text_input(options, "max_players", "Max Spieler", "number"),
        'allow_create_worlds': checkbox_input(options, "allow_create_worlds", "Fehlende Welten automatisch anlegen"),
        'block_disruptive_actions_when_players_online': checkbox_input(options, "block_disruptive_actions_when_players_online", "Neustart und Weltwechsel sperren, wenn Spieler online sind"),
        'server_type': select_input(options, "server_type", "Servertyp", ["PAPER", "PURPUR", "VANILLA"]),
        'minecraft_version': text_input(options, "minecraft_version", "Minecraft-Version"),
        'memory_initial': text_input(options, "memory_initial", "Speicher anfangs"),
        'memory_max': text_input(options, "memory_max", "Speicher maximal"),
        'server_autostart': checkbox_input(options, "server_autostart", "Minecraft beim Add-on-Start automatisch starten"),
        'enable_autopause': checkbox_input(options, "enable_autopause", "Minecraft automatisch stoppen, wenn keine Spieler online sind"),
        'idle_shutdown_minutes': text_input(options, "idle_shutdown_minutes", "Idle Shutdown nach Minuten", "number"),
        'bedrock_enabled': checkbox_input(options, "bedrock_enabled", "Bedrock-Unterstuetzung mit Geyser und Floodgate aktivieren"),
        'bedrock_port': text_input(options, "bedrock_port", "Bedrock UDP-Port", "number"),
        'playit_enabled': checkbox_input(options, "playit_enabled", "playit.gg Steuerung im Ingress aktivieren"),
        'playit_secret': password_input("playit_secret", "playit.gg Secret Key", "Leer lassen = unveraendert"),
        'playit_public_address': text_input(options, "playit_public_address", "playit.gg Adresse fuer User"),
        'mqtt_enabled': checkbox_input(options, "mqtt_enabled", "MQTT Discovery und Befehle aktivieren"),
        'mqtt_status_interval': text_input(options, "mqtt_status_interval", "MQTT Statusintervall", "number"),
        'enable_rcon': checkbox_input(options, "enable_rcon", "RCON fuer Kick/Ban/Backups aktivieren"),
        'rcon_password': password_input("rcon_password", "RCON Passwort", "Leer lassen = unveraendert"),
        'rcon_message_stop_announcement': checkbox_input(options, "rcon_message_stop_announcement", "RCON Stop-Ansage senden"),
        'rcon_message_stop_save': checkbox_input(options, "rcon_message_stop_save", "RCON save-all beim Stop ausfuehren"),
        'rcon_message_backup_save': checkbox_input(options, "rcon_message_backup_save", "RCON save-all/save-off fuer Backups ausfuehren"),
        'log_filter_console_noise': checkbox_input(options, "log_filter_console_noise", "RCON-Rauschen im Addon-Log ausblenden"),
        'security_enabled': checkbox_input(options, "security_enabled", "Security Center aktivieren"),
        'anti_xray_enabled': checkbox_input(options, "anti_xray_enabled", "Paper Anti-Xray verwalten"),
        'anti_xray_engine_mode': select_input(options, "anti_xray_engine_mode", "Anti-Xray Engine-Modus", ["1", "2", "3"]),
        'anti_xray_manage_defaults': checkbox_input(options, "anti_xray_manage_defaults", "Default/Overworld verwalten"),
        'anti_xray_manage_nether': checkbox_input(options, "anti_xray_manage_nether", "Nether verwalten"),
        'anti_xray_manage_end': checkbox_input(options, "anti_xray_manage_end", "End verwalten"),
        'grim_enabled': checkbox_input(options, "grim_enabled", "Grim AntiCheat aktivieren"),
        'grim_auto_update': checkbox_input(options, "grim_auto_update", "Grim automatisch aktualisieren"),
        'grim_auto_compatible_beta': checkbox_input(options, "grim_auto_compatible_beta", "Kompatible Grim-Vorabversion automatisch verwenden"),
        'grim_update_channel': select_input(options, "grim_update_channel", "Grim Update-Kanal", ["stable", "beta"]),
        'grim_punishments_managed': checkbox_input(options, "grim_punishments_managed", "punishments.yml im Ingress verwalten"),
        'grim_public_alerts': checkbox_input(options, "grim_public_alerts", "Oeffentliche Cheatverdacht-Meldungen im Preset verwenden"),
        'grim_public_alert_threshold': text_input(options, "grim_public_alert_threshold", "Oeffentliche Meldung ab VL", "number"),
        'grim_public_alert_interval': text_input(options, "grim_public_alert_interval", "Meldungsintervall", "number"),
        'grim_kick_enabled': checkbox_input(options, "grim_kick_enabled", "Automatischen Kick im Preset verwenden"),
        'grim_kick_threshold': text_input(options, "grim_kick_threshold", "Kick ab VL", "number"),
        'grim_event_log_enabled': checkbox_input(options, "grim_event_log_enabled", "Security-Ereignisse speichern"),
        'grim_event_log_max_entries': text_input(options, "grim_event_log_max_entries", "Eventlog Eintraege", "number"),
        'xray_suspicion_enabled': checkbox_input(options, "xray_suspicion_enabled", "Xray-Verdachtsscore aktivieren"),
        'xray_suspicion_alert_threshold': text_input(options, "xray_suspicion_alert_threshold", "Xray-Verdachtsschwelle", "number"),
        'xray_suspicion_window_minutes': text_input(options, "xray_suspicion_window_minutes", "Xray-Zeitfenster Minuten", "number"),
        'xray_suspicion_rcon_alerts': checkbox_input(options, "xray_suspicion_rcon_alerts", "Xray-Cheatverdacht per RCON melden"),
        'xray_suspicion_alert_cooldown_seconds': text_input(options, "xray_suspicion_alert_cooldown_seconds", "Xray-Meldungsabstand Sekunden", "number"),
        'xray_suspicion_rcon_save_before_scan': checkbox_input(options, "xray_suspicion_rcon_save_before_scan", "Vor Xray-Stats-Scan per RCON speichern"),
        'rcon_alert_target': select_input(options, "rcon_alert_target", "Security RCON Ziel", ["off", "all", "ops", "named_players"]),
        'rcon_alert_players': text_input(options, "rcon_alert_players", "Security RCON Spieler"),
        'rcon_alert_min_severity': select_input(options, "rcon_alert_min_severity", "Security RCON ab Severity", ["low", "medium", "high"]),
        'rcon_alert_cooldown_seconds': text_input(options, "rcon_alert_cooldown_seconds", "Security RCON Cooldown Sekunden", "number"),
        'enable_auto_backup': checkbox_input(options, "enable_auto_backup", "Auto-Backup aktivieren"),
        'backup_on_start': checkbox_input(options, "backup_on_start", "Backup beim Server-Start"),
        'backup_on_shutdown': checkbox_input(options, "backup_on_shutdown", "Backup beim Server-Stop"),
        'backup_on_world_switch': checkbox_input(options, "backup_on_world_switch", "Backup beim Weltwechsel"),
        'backup_interval_hours': text_input(options, "backup_interval_hours", "Auto-Backup Intervall Stunden", "number"),
        'backup_min_interval_minutes': text_input(options, "backup_min_interval_minutes", "Backup Mindestabstand Minuten", "number"),
        'backup_retention_days': text_input(options, "backup_retention_days", "Backups nach Tagen loeschen", "number"),
        'backup_keep_last': text_input(options, "backup_keep_last", "Normale Backups behalten", "number"),
        'ingress_admin_password': password_input("ingress_admin_password", "Neues Admin-Passwort", "Leer lassen = unveraendert"),
        'ingress_admin_users': text_input(options, "ingress_admin_users", "Admin-User ohne Passwort"),
        'plugins_enabled': checkbox_input(options, "plugins_enabled", "Plugin-Download/Preset beim Start verarbeiten"),
        'plugin_browser_enabled': checkbox_input(options, "plugin_browser_enabled", "Ingress Adminpanel aktivieren"),
    }
    hints = {
        "software": "Wirkt erst nach Neustart: Server-Neustart nötig bei Typ, Version, Speicher.",
        "anti-xray": "Security Center aktivieren gilt auch für Grim und X-Ray-Verdacht.",
        "bedrock": "Der UDP-Port ist in der Add-on-Definition statisch freigegeben. Der Schalter steuert Geyser und Floodgate.",
        "grim": "Grim nutzt standardmäßig stabile Releases. Auto-Beta verwendet bei Bedarf eine kompatible Vorabversion. Bedrock-Spieler über Geyser werden von Grim nicht geprüft.",
        "backup-aufbewahrung": "Persistent markierte Backups sind von Tages- und Anzahl-Rotation ausgenommen.",
        "admin-zugang": "Admin-Nutzer kommagetrennt: Home-Assistant-Username, User-ID oder E-Mail aus den Ingress-Headern. Leere Passwortfelder bleiben unverändert.",
    }
    field_hints = {
        "server_type": "PAPER, PURPUR oder VANILLA",
        "minecraft_version": "LATEST = jeweils neueste",
        "memory_initial": "z. B. 1G",
    }
    for key, hint in field_hints.items():
        fields[key] = fields[key].replace("</span>", f'<small class="admin-note">{hint}</small></span>', 1)
    selectors, navigation, panels, rules = [], [], [], []
    previous_section = None
    for section, group_id, title, keys in ADMIN_CONFIG_GROUPS:
        checked = " checked" if group_id == "software" else ""
        selectors.append(
            f'<input class="admin-selector" type="radio" name="admin_group" id="admin-{group_id}" '
            f'value="{group_id}" aria-label="{html.escape(title)}" aria-controls="group-{group_id}"{checked}>'
        )
        if section != previous_section:
            navigation.append(f'<div class="admin-section">{section}</div>')
            previous_section = section
        subtitle = {"grunddaten": "Name, Owner, MOTD", "spiel": "Modus, Schwierigkeit, Spieler"}.get(group_id, "")
        navigation.append(
            f'<label class="admin-nav-item" for="admin-{group_id}">{html.escape(title)}'
            f'<span class="admin-marker" data-marker="{group_id}"></span>'
            f'<small>{subtitle}</small></label>'
        )
        rows = "".join(f'<div class="admin-row">{fields[key]}</div>' for key in keys)
        hint = f'<p class="admin-note">{html.escape(hints[group_id])}</p>' if group_id in hints else ""
        gate = admin_gate if group_id == "admin-zugang" else ""
        panels.append(
            f'<section class="admin-panel" id="group-{group_id}" data-group="{group_id}" '
            f'aria-labelledby="heading-{group_id}"><h2 id="heading-{group_id}">{html.escape(title)}</h2>'
            f'{rows}{hint}{gate}</section>'
        )
        rules.append(f'#admin-{group_id}:checked ~ .admin-layout #group-{group_id} {{ display: block; }}')
        rules.append(f'#admin-{group_id}:checked ~ .admin-layout label[for="admin-{group_id}"] {{ border-color: var(--admin-accent); color: var(--admin-accent); background: var(--admin-surface); }}')
        rules.append(f'#admin-{group_id}:focus-visible ~ .admin-layout label[for="admin-{group_id}"] {{ outline: 2px solid var(--admin-accent); }}')
    # The gate's logout form stays outside the shared configuration form.
    logout = '<form id="admin-logout" method="post" action="./admin_logout"></form>'
    return f"""
    <style>
      .admin-config {{ --admin-bg:#18181f; --admin-surface:#23232d; --admin-fg:#f2f2f5; --admin-muted:#a3a5b5; --admin-border:#3a3b4a; --admin-accent:#4c6ef5; --admin-warn:#ffd43b;
        display:block; position:relative; font:12px/1.45 system-ui,sans-serif; color:var(--admin-fg); background:var(--admin-bg); padding:12px; }}
      .admin-selector {{ position:absolute; width:1px; height:1px; opacity:0; padding:0; }}
      .admin-layout {{ display:flex; gap:14px; align-items:stretch; }}
      .admin-nav {{ width:210px; flex:none; }}
      .admin-section {{ color:var(--admin-muted); font-size:10px; text-transform:uppercase; margin:12px 0 4px; }}
      .admin-nav-item {{ display:block; padding:6px 10px; border:1px solid transparent; border-radius:4px; color:inherit; font-size:12px; font-weight:400; cursor:pointer; }}
      .admin-nav-item small {{ color:var(--admin-muted); font-size:11px; margin-left:4px; }}
      .admin-marker {{ float:right; color:var(--admin-warn); }}
      .admin-panels {{ display:flex; flex:1; min-width:0; }}
      .admin-panel {{ display:none; flex:1; min-width:0; background:var(--admin-surface); border:1px solid var(--admin-border); border-radius:6px; padding:12px 14px; }}
      .admin-panel h2 {{ font-size:13px; margin:0 0 8px; }}
      .admin-row {{ padding:7px 0; border-top:1px solid var(--admin-border); }}
      .admin-row:first-of-type {{ border-top:0; }}
      .admin-row label {{ display:flex; flex-direction:row; justify-content:space-between; align-items:center; gap:12px; color:inherit; font-size:12px; font-weight:400; }}
      .admin-row label.check input {{ order:1; }}
      .admin-row label small {{ display:block; }}
      .admin-row input:not([type=checkbox]), .admin-row select {{ box-sizing:border-box; width:180px; max-width:50%; margin:0; min-width:0; background:var(--admin-bg); color:inherit; border:1px solid var(--admin-border); border-radius:4px; padding:3px 8px; }}
      .admin-row [data-dirty="true"] {{ outline:2px dashed var(--admin-accent); outline-offset:2px; }}
      .admin-note {{ color:var(--admin-muted); font-size:11px; }}
      .admin-savebar {{ position:sticky; bottom:8px; margin-top:12px; padding:8px 12px; border:1px solid var(--admin-border); border-radius:6px; background:var(--admin-surface); display:flex; gap:12px; justify-content:space-between; align-items:center; }}
      .admin-savebar button {{ background:var(--admin-bg); color:inherit; border:1px solid var(--admin-border); border-radius:4px; padding:4px 10px; margin:0; font-size:11px; }}
      .admin-savebar button[type=submit] {{ background:var(--admin-accent); color:#fff; }}
      .admin-changes {{ padding:12px; overflow-wrap:anywhere; }}
      .admin-changes[hidden] {{ display:none; }}
      @media (prefers-color-scheme:light) {{ .admin-config {{ --admin-bg:#f6f7f9; --admin-surface:#fff; --admin-fg:#1c1e24; --admin-muted:#5b6070; --admin-border:#d5d8df; --admin-accent:#3b5bdb; --admin-warn:#b36b00; }} }}
      @media (max-width:600px) {{ .admin-layout {{ gap:8px; }} .admin-nav {{ width:140px; }} .admin-nav-item {{ padding:6px 4px; }} .admin-row label {{ flex-wrap:wrap; }} .admin-row input:not([type=checkbox]), .admin-row select {{ width:100%; max-width:100%; }} .admin-savebar {{ flex-wrap:wrap; }} }}
      {''.join(rules)}
    </style>
    {logout}
    <form method="post" action="./save_config" class="admin-config" id="admin-config">
      <input type="hidden" name="return_tab" value="admin">
      <input type="hidden" name="config_keys" value="{','.join(CONFIG_FORM_FIELDS)}">
      {''.join(selectors)}
      <div class="admin-layout">
        <nav class="admin-nav" aria-label="Admin-Bereiche">{''.join(navigation)}</nav>
        <div class="admin-panels">{''.join(panels)}</div>
      </div>
      <div class="admin-savebar">
        <span class="admin-note" id="admin-summary" role="status">Keine ungespeicherten Änderungen.</span>
        <span><button type="reset">Verwerfen</button> <button type="button" id="admin-show-changes" aria-expanded="false" aria-controls="admin-changes">Änderungen anzeigen</button> <button type="submit">Speichern</button></span>
      </div>
      <div id="admin-changes" class="admin-changes" hidden></div>
      <noscript><p class="admin-note">Änderungsmarker und Änderungsübersicht benötigen JavaScript. Gruppenwahl, Verwerfen und Speichern funktionieren auch ohne JavaScript.</p></noscript>
    </form>
    """ + ADMIN_CONFIG_SCRIPT


ADMIN_CONFIG_SCRIPT = """
<script>
(() => {
  const form = document.getElementById('admin-config');
  const fields = [...form.querySelectorAll('.admin-row input, .admin-row select')];
  const value = field => field.type === 'checkbox' ? field.checked : field.value;
  const initial = new Map(fields.map(field => [field, value(field)]));
  const summary = document.getElementById('admin-summary');
  const changes = document.getElementById('admin-changes');
  const showChanges = document.getElementById('admin-show-changes');
  const changedFields = () => fields.filter(field => value(field) !== initial.get(field));
  function refresh() {
    const changed = changedFields();
    const groups = new Map();
    fields.forEach(field => field.dataset.dirty = String(changed.includes(field)));
    changed.forEach(field => {
      const panel = field.closest('[data-group]');
      groups.set(panel, (groups.get(panel) || 0) + 1);
    });
    form.querySelectorAll('[data-marker]').forEach(marker => {
      const panel = document.getElementById('group-' + marker.dataset.marker);
      marker.textContent = groups.has(panel) ? '● ' + groups.get(panel) : '';
    });
    summary.textContent = changed.length
      ? changed.length + (changed.length === 1 ? ' ungespeicherte Änderung' : ' ungespeicherte Änderungen') + ' in ' + [...groups.keys()].map(panel => '„' + panel.querySelector('h2').textContent + '“').join(', ') + '. Weitere Gruppen unverändert.'
      : 'Keine ungespeicherten Änderungen.';
    changes.replaceChildren();
    if (!changed.length) changes.textContent = 'Keine ungespeicherten Änderungen.';
    changed.forEach(field => {
      const row = document.createElement('p');
      const title = field.closest('[data-group]').querySelector('h2').textContent;
      const label = field.closest('label').querySelector('span').firstChild.textContent;
      const display = val => typeof val === 'boolean' ? (val ? 'An' : 'Aus') : val;
      row.textContent = title + ' – ' + label + ': ' + (field.type === 'password'
        ? 'Passwort geändert' : display(initial.get(field)) + ' → ' + display(value(field)));
      changes.append(row);
    });
  }
  form.addEventListener('input', refresh);
  form.addEventListener('change', refresh);
  form.addEventListener('reset', () => {
    setTimeout(() => { changes.hidden = true; showChanges.setAttribute('aria-expanded', 'false'); refresh(); }, 0);
  });
  showChanges.addEventListener('click', () => {
    refresh();
    changes.hidden = !changes.hidden;
    showChanges.setAttribute('aria-expanded', String(!changes.hidden));
  });
  form.addEventListener('submit', () => {
    // Send only changed keys; absent checkboxes among these explicitly mean false.
    form.elements.config_keys.value = changedFields().map(field => field.name).join(',');
  });
  refresh();
})();
</script>
"""


def render_backup_panel(options, status, is_admin):
    active_world = str(status.get("active_world") or status.get("active_world_id") or options.get("active_world") or "world")
    world_choices = []
    seen = set()
    dynamic_values = [
        str(item.get("folder") or "")
        for item in (status.get("worlds_dynamic") or [])
        if not item.get("archived") and str(item.get("status") or "") not in {"Missing", "Fehlerhaft"}
    ]
    for value in [active_world, *dynamic_values]:
        value = value.strip()
        if not value or value.lower() in seen:
            continue
        seen.add(value.lower())
        selected = " selected" if value == active_world else ""
        world_choices.append(f"<option value='{html.escape(value)}'{selected}>{html.escape(value)}</option>")
    backup_rows = []
    backups = list_backups()
    for backup in backups:
        quoted = quote(backup["name"])
        persistent = bool(backup["persistent"])
        status_label = "<span class='good'>Persistent</span>" if persistent else "<span class='muted'>normal</span>"
        mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(backup["mtime"] or 0)))
        world = html.escape(backup.get("world") or "unbekannt")
        reason = html.escape(backup.get("reason") or "")
        persist_action = "unpersist" if persistent else "persist"
        persist_label = "Persistent entfernen" if persistent else "Persistent setzen"
        admin_actions = ""
        if is_admin:
            admin_actions = (
                f"<form method='post' action='./backup_action?action={persist_action}&backup={quoted}'>"
                f"<button type='submit'>{persist_label}</button></form>"
                f"<form method='post' action='./backup_action?action=delete&backup={quoted}' onsubmit=\"return confirm('Backup wirklich loeschen?')\">"
                "<button class='danger' type='submit'>Loeschen</button></form>"
                f"<form method='post' action='./backup_action?action=restore&backup={quoted}' onsubmit=\"return confirm('Restore ersetzt den Minecraft-Datenstand. Wirklich fortfahren?')\">"
                "<input type='hidden' name='confirm' value='restore'>"
                "<button class='warning' type='submit'>Restore</button></form>"
            )
        backup_rows.append(
            f"<tr><td><code>{html.escape(backup['name'])}</code></td><td>{mtime}</td><td>{world}</td>"
            f"<td>{reason}</td><td>{backup['size_mb']:.1f} MB</td><td>{status_label}</td><td>{admin_actions}</td></tr>"
        )
    table = "\n".join(backup_rows) or "<tr><td colspan='7' class='empty'>Keine Backups vorhanden.</td></tr>"
    disabled = "" if is_admin else " disabled"
    return f"""
  <h1>Backup</h1>
  <div class="panel">
    <div class="grid">
      <div class="metric"><div class="label">Backups</div><div class="value">{html.escape(str(status.get('backup_count', 0)))}</div></div>
      <div class="metric"><div class="label">Gesamtgroesse</div><div class="value">{html.escape(str(status.get('backup_total_mb', 0)))} MB</div></div>
      <div class="metric"><div class="label">Letztes Backup</div><div class="value">{html.escape(str(status.get('latest_backup') or 'keins'))}</div></div>
      <div class="metric"><div class="label">Aktive Welt</div><div class="value">{html.escape(active_world)}</div></div>
    </div>
  </div>
  <div class="panel">
    <h2>Backup-Konfiguration</h2>
    <form method="post" action="./save_config" class="config-form">
      <input type="hidden" name="return_tab" value="backup">
      <input type="hidden" name="config_keys" value="backup_interval_hours,backup_retention_days,backup_min_interval_minutes,backup_keep_last,enable_auto_backup,backup_on_start,backup_on_shutdown,backup_on_world_switch">
      <div class="form-grid">
        {text_input(options, "backup_interval_hours", "Auto-Backup Intervall Stunden", "number")}
        {text_input(options, "backup_retention_days", "Backups nach Tagen loeschen", "number")}
        {text_input(options, "backup_min_interval_minutes", "Backup Mindestabstand Minuten", "number")}
        {text_input(options, "backup_keep_last", "Normale Backups behalten", "number")}
      </div>
      <div class="checks">
        {checkbox_input(options, "enable_auto_backup", "Auto-Backup aktivieren")}
        {checkbox_input(options, "backup_on_start", "Backup beim Server-Start")}
        {checkbox_input(options, "backup_on_shutdown", "Backup beim Server-Stop")}
        {checkbox_input(options, "backup_on_world_switch", "Backup beim Weltwechsel")}
      </div>
      <p class="hint">Persistent markierte Backups werden von Tages- und Anzahl-Rotation ausgenommen, bis das Flag entfernt oder das Backup geloescht wird.</p>
      <button type="submit"{disabled}>Backup-Konfiguration speichern</button>
    </form>
  </div>
  <div class="panel">
    <h2>Manuelles Backup</h2>
    <form method="post" action="./backup_action?action=backup_now">
      <label>Welt
        <select name="world">{''.join(world_choices)}</select>
      </label>
      <button type="submit"{disabled}>Backup now</button>
    </form>
    <p class="hint">Backups sichern den gesamten Minecraft-Datenordner. Die Welt-Auswahl wird im Dateinamen/Eintrag vermerkt, damit Restore-Listen pro Welt nachvollziehbar bleiben.</p>
  </div>
  <div class="panel">
    <h2>Vorhandene Backups</h2>
    <table>
      <thead><tr><th>Datei</th><th>Datum</th><th>Welt</th><th>Grund</th><th>Groesse</th><th>Status</th><th>Aktionen</th></tr></thead>
      <tbody>{table}</tbody>
    </table>
  </div>"""


def render_systemmessages_panel(options, status, is_admin):
    rows = [
        (
            "Server-Stop Ansage",
            "rcon_message_stop_announcement",
            "say Server is stopping",
            "Chat: Server is stopping",
        ),
        (
            "Server-Stop Save",
            "rcon_message_stop_save",
            "save-all flush",
            "Log/Chat: Saved the game",
        ),
        (
            "Backup Save/Frieren",
            "rcon_message_backup_save",
            "save-all flush, save-off, save-on",
            "Log/Chat: Saved the game / saving disabled/enabled",
        ),
        (
            "Xray Stats Save",
            "xray_suspicion_rcon_save_before_scan",
            "save-all",
            "Log/Chat: Saved the game",
        ),
        (
            "Xray Cheatverdacht",
            "xray_suspicion_rcon_alerts",
            "say [Security] Cheatverdacht ...",
            "Chat: [Security] Cheatverdacht ...",
        ),
    ]
    body = []
    for label, key, command, visible in rows:
        active = bool(options.get(key))
        status_label = "<span class='good'>Aktiv</span>" if active else "<span class='muted'>Aus</span>"
        body.append(
            f"<tr><td>{html.escape(label)}</td><td><code>{html.escape(command)}</code></td>"
            f"<td>{html.escape(visible)}</td><td>{status_label}</td></tr>"
        )
    disabled = "" if is_admin else " disabled"
    rcon_state = "<span class='good'>Aktiv</span>" if rcon_available(options) else "<span class='bad'>Nicht verfuegbar</span>"
    return f"""
  <h1>Systemmessages</h1>
  <div class="panel">
    <div class="grid">
      <div class="metric"><div class="label">RCON</div><div class="value">{rcon_state}</div></div>
      <div class="metric"><div class="label">Server</div><div class="value">{html.escape(str(status.get('control_state') or 'unknown'))}</div></div>
      <div class="metric"><div class="label">Aktive Welt</div><div class="value">{html.escape(str(status.get('active_world') or 'unknown'))}</div></div>
    </div>
  </div>
  <div class="panel">
    <h2>Aktuelle RCON-Systemmeldungen</h2>
    <table>
      <thead><tr><th>Quelle</th><th>RCON-Kommando</th><th>Sichtbare Meldung</th><th>Status</th></tr></thead>
      <tbody>{''.join(body)}</tbody>
    </table>
  </div>
  <div class="panel">
    <h2>Schalter</h2>
    <form method="post" action="./save_config" class="config-form">
      <input type="hidden" name="return_tab" value="systemmessages">
      <input type="hidden" name="config_keys" value="rcon_message_stop_announcement,rcon_message_stop_save,rcon_message_backup_save,xray_suspicion_rcon_save_before_scan,xray_suspicion_rcon_alerts">
      <div class="form-grid">
        {bool_select_input(options, "rcon_message_stop_announcement", "Server-Stop Ansage senden")}
        {bool_select_input(options, "rcon_message_stop_save", "Beim Server-Stop save-all flush ausfuehren")}
        {bool_select_input(options, "rcon_message_backup_save", "Bei Backups per RCON speichern und Saving kurz einfrieren")}
        {bool_select_input(options, "xray_suspicion_rcon_save_before_scan", "Vor Xray-Stats-Scan per RCON speichern")}
        {bool_select_input(options, "xray_suspicion_rcon_alerts", "Xray-Cheatverdacht per RCON melden")}
      </div>
      <p class="hint">Einige Meldungen wie <code>Saved the game</code> kommen direkt vom Minecraft-Server als Antwort auf <code>save-all</code>. Abschalten bedeutet deshalb, das jeweilige RCON-save-all fuer diesen Zweck nicht mehr auszufuehren.</p>
      <button type="submit"{disabled}>Systemmessages speichern</button>
    </form>
  </div>"""


def render_autorefresh_panel(disabled_until=0):
    now = int(time.time())
    disabled = disabled_until > now
    checked = " checked" if disabled else ""
    remaining = max(0, disabled_until - now)
    status = f"Aus fuer noch ca. {remaining // 60 + 1} Minuten" if disabled else "Aktiv"
    status_class = "warning" if disabled else "good"
    return f"""
  <div class="panel">
    <h2>Auto-Refresh</h2>
    <form method="post" action="./autorefresh_action" class="inline-controls">
      <label class="check"><input type="checkbox" name="disable_autorefresh"{checked}><span>Auto-Refresh im Ingress fuer 5 Minuten pausieren</span></label>
      <button type="submit">Uebernehmen</button>
    </form>
    <p class="{status_class}">Status: {html.escape(status)}</p>
    <p class="hint">Die Pause endet automatisch nach 5 Minuten oder beim naechsten Serverstart.</p>
  </div>"""


def render_admin_gate(options, is_admin, is_ha_admin, admin_user="", detected_users="keiner", logout_form=""):
    password = admin_password(options)
    allowlist = admin_user_allowlist(options)
    detected_user_hint = (
        f"Erkannter HA-User: <code>{html.escape(detected_users)}</code>"
        if detected_users != "keiner"
        else ""
    )
    user_mode_text = "Start, Stop, Neustart, Weltwechsel, JAR-Explorer, Spieler-Kick/Ban, Banliste und playit Stop sind freigegeben."
    auto_admin_hint = (
        f"<p class=\"hint\">{detected_user_hint}</p>"
        if detected_user_hint
        else (
            "<p class=\"hint\">Automatischer Adminmodus ist in dieser Ingress-Umgebung nicht verfuegbar. Nutze das Admin-Passwort.</p>"
            if allowlist
            else ""
        )
    )
    if is_ha_admin or admin_user:
        source = (
            "weil dein Home-Assistant-User Admin ist"
            if is_ha_admin
            else f"weil dein Home-Assistant-User `{html.escape(admin_user)}` in der Admin-User-Liste steht"
        )
        password_note = (
            " Normale User koennen den Adminmodus zusaetzlich per Passwort entsperren."
            if password
            else " Setze unten ein Passwort, wenn normale User den Adminmodus ebenfalls entsperren duerfen."
        )
        return f"""
  <div class="panel mode-panel">
    <h2>Adminmodus</h2>
    <p class="good">Automatisch aktiv, {source}.</p>
    <p>{password_note}</p>
  </div>"""
    if not password:
        return f"""
  <div class="panel mode-panel">
    <h2>User-Modus</h2>
    <p>{user_mode_text}</p>
    {auto_admin_hint}
    <p class="hint">Adminmodus ist nur fuer Home-Assistant-Admins aktiv. Ein Admin kann optional ein Passwort fuer normale User setzen.</p>
  </div>"""
    if is_admin:
        logout_button = '<button type="submit">Adminmodus verlassen</button>'
        if logout_form:
            logout_control = f'<button type="submit" form="{html.escape(logout_form)}">Adminmodus verlassen</button>'
        else:
            logout_control = f'<form method="post" action="./admin_logout">{logout_button}</form>'
        return f"""
  <div class="panel mode-panel">
    <h2>Adminmodus</h2>
    <p class="good">Aktiv. Konfiguration ist freigeschaltet.</p>
    {logout_control}
  </div>"""
    return f"""
  <div class="panel mode-panel">
    <h2>User-Modus</h2>
    <p>{user_mode_text}</p>
    {auto_admin_hint}
    <form method="post" action="./admin_login" class="login-form">
      {password_input("ingress_admin_password", "Admin-Passwort")}
      <button type="submit">Adminmodus entsperren</button>
    </form>
  </div>"""


def render_playit_panel(options, status, is_admin=False):
    enabled = bool(options.get("playit_enabled"))
    secret_set = bool(str(options.get("playit_secret") or ""))
    state = str(status.get("playit_state") or ("disabled" if not enabled else "unknown"))
    detected_address = str(status.get("playit_address") or "").strip()
    configured_address = str(options.get("playit_public_address") or "").strip()
    address = detected_address or configured_address
    state_class = "good" if state == "running" else "pending" if state in {"starting", "stopping"} else "muted"
    start_disabled = "" if secret_set else " disabled"
    restart_disabled = "" if secret_set else " disabled"
    hint = (
        "Secret Key fehlt. Erzeuge ihn im playit.gg Setup und speichere ihn in der Konfiguration."
        if not secret_set
        else "Tunnel-Ziel in playit.gg: Minecraft Java auf 127.0.0.1:25565."
    )
    address_value = html.escape(address if address else ("Adresse nicht hinterlegt" if state == "running" else "nicht verfuegbar"))
    address_class = "good" if address else "muted"
    start_controls = (
        f"""
      <form method="post" action="./playit_action?action=start"><input type="hidden" name="return_tab" value="dashboard"><button type="submit"{start_disabled}>playit Start</button></form>
      <form method="post" action="./playit_action?action=restart"><input type="hidden" name="return_tab" value="dashboard"><button class="warning" type="submit"{restart_disabled}>playit Neustart</button></form>"""
        if is_admin
        else ""
    )
    mode_hint = "User duerfen den Tunnel stoppen. Start und Neustart bleiben Adminmodus." if not is_admin else hint
    return f"""
  <div class="panel">
    <h2>playit.gg</h2>
    <div class="grid">
      <div class="metric"><div class="label">Steuerung</div><div class="value">{'Aktiv' if enabled else 'Aus'}</div></div>
      <div class="metric"><div class="label">Secret</div><div class="value">{'Gesetzt' if secret_set else 'Fehlt'}</div></div>
      <div class="metric"><div class="label">Status</div><div class="value {state_class}">{html.escape(state)}</div></div>
      <div class="metric"><div class="label">Adresse</div><div class="value {address_class}">{address_value}</div></div>
    </div>
    <div style="margin-top: 14px;">
      {start_controls}
      <form method="post" action="./playit_action?action=stop"><input type="hidden" name="return_tab" value="dashboard"><button class="danger" type="submit">playit Stop</button></form>
    </div>
    <p class="hint">{html.escape(mode_hint)}</p>
  </div>"""


def plugin_pins_active(options):
    """Dieselben Bedingungen wie beim Start, einschliesslich Anticheat-Profil und Servertyp."""
    supported = str(options.get("server_type", "PAPER")).upper() in {"PAPER", "PURPUR"}
    try:
        effective = load_security_module().effective_anticheat_config(options)
    except ValueError:
        effective = options  # Gleicher Options-Rueckfall wie resolve_grim.
    return {
        "bedrock": supported and bool(options.get("bedrock_enabled")),
        "grim": supported and bool(effective.get("security_enabled")) and bool(effective.get("grim_enabled", True)),
    }


def start_plugin_pins_check(pins):
    """Faellige Versionspruefung im Hintergrund anstossen (nie blockierend, nur mit vorhandenem Datenverzeichnis)."""
    try:
        if DATA_DIR.is_dir():
            pins.maybe_start_background_check(DATA_DIR)
    except Exception:
        pass


def render_plugin_pins_banner(options):
    """Dashboard-Hinweisband; nur sichtbar, wenn Updates da sind."""
    try:
        pins = load_plugin_pins_module()
        start_plugin_pins_check(pins)
        rows = pins.pending_updates(pins.status_rows(DATA_DIR), plugin_pins_active(options))
    except Exception:
        return ""
    if not rows:
        return ""
    names = ", ".join(f"{row['label']} {row['latest_version']}" for row in rows)
    noun = "Plugin-Update verfügbar" if len(rows) == 1 else "Plugin-Updates verfügbar"
    return (
        "<div class='panel pins-banner'>"
        f"<span class='pending'>{len(rows)} {noun}</span> ({html.escape(names)}) "
        "&nbsp;→ <a href='./?tab=plugins' style='color:#9cc9ef'>Zu Plugin-Versionen</a></div>"
    )


def render_plugin_pins_panel(options, is_admin=False, restart_form=""):
    """Reiter Plugins: Block „Plugin-Versionen (fest gepinnt)“ und Einstellungen."""
    pins = load_plugin_pins_module()
    start_plugin_pins_check(pins)
    rows = pins.status_rows(DATA_DIR)
    settings = pins.load_settings(DATA_DIR)
    cache = pins.load_check(DATA_DIR)
    disabled = "" if is_admin else " disabled"
    esc = html.escape
    classes = {"ok": "good", "update": "pending", "differs": "muted", "error": "bad", "unchecked": "muted"}
    body = []
    for row in rows:
        pid = esc(row["id"], quote=True)
        status_html = f"<span class='{classes.get(row['status'], 'muted')}'>{esc(row['status_text'])}</span>"
        if row["status"] == "differs" and row["update"]:
            status_html += "<br><span class='pending'>Update verfügbar</span>"
        installed = esc(row["installed"])
        if row["chosen"]:
            installed = f"<span class='pending'>{installed}</span>"
        actions = []
        if row["update"]:
            actions.append(
                f"<form method='post' action='./plugin_pins_action?action=update'><input type='hidden' name='plugin' value='{pid}'>"
                f"<button type='submit'{disabled}>Aktualisieren</button></form>"
            )
        if row["versions"]:
            choices = "".join(
                f"<option value='{esc(version, quote=True)}'{' selected' if version == row['target'] else ''}>{esc(version)}</option>"
                for version in row["versions"]
            )
            actions.append(
                "<details class='pins-choose'><summary class='button ghost'>Version wählen ▾</summary>"
                f"<form method='post' action='./plugin_pins_action?action=select'><input type='hidden' name='plugin' value='{pid}'>"
                f"<select name='version'{disabled}>{choices}</select><button type='submit'{disabled}>Wählen</button></form></details>"
            )
        if row["chosen"]:
            actions.append(
                f"<form method='post' action='./plugin_pins_action?action=reset'><input type='hidden' name='plugin' value='{pid}'>"
                f"<button class='ghost' type='submit'{disabled}>Zurück auf Add-on-Stand</button></form>"
            )
        body.append(
            f"<tr><td><b>{esc(row['label'])}</b><br><span class='muted' style='font-size:12px'>{esc(row['subtitle'])}</span></td>"
            f"<td>{esc(row['builtin'])}</td><td>{installed}</td><td>{esc(row['latest'])}</td>"
            f"<td>{status_html}</td><td>{' '.join(actions)}</td></tr>"
        )

    def option(value, label, current):
        return f"<option value='{value}'{' selected' if value == current else ''}>{label}</option>"

    interval = "".join(
        option(value, label, settings["check_interval"])
        for value, label in (("off", "aus"), ("daily", "täglich"), ("weekly", "wöchentlich"))
    )
    auto = "".join(option(value, label, settings["auto_update"]) for value, label in (("off", "aus"), ("patch", "nur Patch-Versionen")))
    backup_checked = " checked" if settings["backup_before_update"] else ""
    submit = "this.form.submit()"
    return f"""
  <div class="panel pins-panel">
    <h2>Plugin-Versionen (fest gepinnt)</h2>
    <div class="muted" style="margin-bottom:12px">Jede Datei wird vor der Installation gegen ihren Prüfwert (Hash) geprüft. Den Hash holt das Add-on selbst von der Quelle, du musst nichts eintragen.</div>
    <table>
      <thead><tr><th>Plugin</th><th>Eingebaut (Add-on)</th><th>Installiert</th><th>Neueste gefunden</th><th>Status</th><th>Aktion</th></tr></thead>
      <tbody>{''.join(body)}</tbody>
    </table>
    <div class="pins-note">Letzte Prüfung: {esc(pins.format_check_time(cache.get('checked_at')))} ·
      <form method="post" action="./plugin_pins_action?action=check"><button class="ghost" type="submit"{disabled}>Jetzt prüfen</button></form></div>
  </div>
  <div class="panel pins-panel">
    <h3>Einstellungen</h3>
    <form method="post" action="./plugin_pins_action?action=settings" class="pins-settings">
      <input type="hidden" name="settings_form" value="plugin_pins">
      <div>Nach neuen Versionen suchen: <select name="check_interval" onchange="{submit}"{disabled}>{interval}</select></div>
      <div>Updates automatisch installieren: <select name="auto_update" onchange="{submit}"{disabled}>{auto}</select></div>
      <div><label class="check"><input type="checkbox" name="backup_before_update" value="true"{backup_checked} onchange="{submit}"{disabled}> Vor jedem Update ein Backup anlegen</label></div>
      <noscript><button type="submit"{disabled}>Speichern</button></noscript>
    </form>
    <div class="hint">Änderung wird erst beim nächsten Serverstart wirksam. {restart_form}</div>
  </div>"""


def render_bedrock_panel(status, options, is_admin=False):
    enabled = bool(status.get("bedrock_enabled"))
    state = str(status.get("bedrock_state") or ("inactive" if not enabled else "unknown"))
    if not enabled:
        controls = (
            """
    <div class="button-row" style="margin-top:14px">
      <form method="post" action="./bedrock_action?action=enable"><button type="submit">Bedrock aktivieren</button></form>
    </div>"""
            if is_admin
            else ""
        )
        return f"""
  <div class="panel">
    <h2>Bedrock</h2>
    <div class="grid">
      <div class="metric"><div class="label">Bedrock-Unterstuetzung</div><div class="value muted">Inaktiv</div></div>
    </div>
    {controls}
  </div>"""
    state_class = "good" if state == "active" else "pending" if state in {"prepared", "unknown"} else "warning"
    state_text = "Aktiv" if state == "active" else "Fehler" if state == "error" else "Vorbereitet"
    restart_disabled = "" if status.get("online") else " disabled"
    controls = (
        f"""
    <div class="button-row" style="margin-top:14px">
      <form method="post" action="./bedrock_action?action=disable"><button class="danger" type="submit">Bedrock deaktivieren</button></form>
      <form method="post" action="./bedrock_action?action=restart"><button class="warning" type="submit"{restart_disabled}>Neustart anwenden</button></form>
    </div>
    <p class="hint">Bedrock laeuft ueber Geyser/Floodgate-Plugins. Aktivieren oder Deaktivieren wird beim naechsten Minecraft-Start wirksam.</p>"""
        if is_admin
        else ""
    )
    return f"""
  <div class="panel">
    <h2>Bedrock</h2>
    <div class="grid">
      <div class="metric"><div class="label">Bedrock-Unterstuetzung</div><div class="value {state_class}">{state_text}</div></div>
      <div class="metric"><div class="label">Geyser</div><div class="value">{html.escape(str(status.get('geyser_status') or 'unknown'))}</div></div>
      <div class="metric"><div class="label">Floodgate</div><div class="value">{html.escape(str(status.get('floodgate_status') or 'unknown'))}</div></div>
      <div class="metric"><div class="label">UDP-Port</div><div class="value">{html.escape(str(status.get('bedrock_port') or 19132))}</div></div>
      <div class="metric"><div class="label">Authentifizierung</div><div class="value">{html.escape(str(status.get('bedrock_auth') or 'floodgate'))}</div></div>
    </div>
    {f"<p class='hint'>{html.escape(str(status.get('bedrock_message') or ''))}</p>" if status.get('bedrock_message') else ""}
    {controls}
  </div>"""


def status_class(ok, warning=False, disabled=False):
    if disabled:
        return "muted"
    if ok:
        return "good"
    return "pending" if warning else "warning"


def render_security_panel(options, status, is_admin=False, show_moderation=False):
    security = status.get("security") if isinstance(status.get("security"), dict) else {}
    enabled = bool(security.get("enabled", options.get("security_enabled", True)))
    anti = security.get("anti_xray") if isinstance(security.get("anti_xray"), dict) else {}
    grim = security.get("grim") if isinstance(security.get("grim"), dict) else {}
    punishments = security.get("punishments") if isinstance(security.get("punishments"), dict) else {}
    events = security.get("events") if isinstance(security.get("events"), dict) else {}
    xray = security.get("xray_suspicion") if isinstance(security.get("xray_suspicion"), dict) else {}
    via = security.get("via_version") if isinstance(security.get("via_version"), dict) else {}
    bedrock = security.get("bedrock_compatibility") if isinstance(security.get("bedrock_compatibility"), dict) else {}
    overall_class = status_class(bool(security.get("healthy")), bool(security.get("warnings")), not enabled)
    overall_text = "Aktiv" if enabled and security.get("healthy") else "Warnung" if enabled else "Deaktiviert"
    grim_text = "Fehlerhaft" if grim.get("healthy") is False else "Installiert" if grim.get("installed") else "Fehlt" if grim.get("requested") else "Deaktiviert"
    grim_class = "warning" if grim.get("healthy") is False else status_class(bool(grim.get("installed")), bool(grim.get("warnings")) or grim.get("loaded") is None, not grim.get("requested"))
    anti_text = "Aktiv" if anti.get("configured") and anti.get("requested") else "Deaktiviert" if not anti.get("requested") else "Nicht bestaetigt"
    punish_text = f"{punishments.get('categories', 0)} Kategorien" if punishments.get("file_exists") else "Noch nicht initialisiert"
    warning = bedrock.get("warning") or ""
    beta_button = (
        "<form method='post' action='./?security_action=grim_beta'><button class='warning' type='submit'>Kompatible Vorabversion testen</button></form>"
        if grim.get("latest_available_channel") == "beta_or_snapshot" and grim.get("update_available")
        else ""
    )
    via_button = (
        "<form method='post' action='./?security_action=fix_viaversion'><button class='warning' type='submit'>ViaVersion-Einstellung korrigieren</button></form>"
        if via.get("placement_rotation_fix_enabled")
        else ""
    )
    xray_import_button = (
        "<form method='post' action='./?security_action=xray_import' onsubmit=\"return confirm('Aktuelle Stats als Test-Beobachtungen importieren? Das kann bestehende Erz-Zaehler in den Verdachtsscore uebernehmen.')\"><button class='warning' type='submit'>Aktuelle Xray-Stats importieren</button></form>"
        if is_admin and xray.get("stats_polling")
        else ""
    )
    xray_reset_button = (
        "<form method='post' action='./?security_action=xray_reset' onsubmit=\"return confirm('Xray-Verdachtsscore wirklich zuruecksetzen? Beim naechsten Scan wird eine neue Baseline aus den aktuellen Stats angelegt.')\"><button class='danger' type='submit'>Xray-Score zuruecksetzen</button></form>"
        if is_admin
        else ""
    )
    xray_rows = []
    for player in xray.get("top_players") or []:
        cls = "warning" if player.get("alerting") else "pending" if int(player.get("score") or 0) else "muted"
        player_name = str(player.get("player") or "")
        xray_action = (
            f"<form method='post' action='./?security_action=xray_reset_player' onsubmit=\"return confirm('Xray-Score fuer {html.escape(player_name)} zuruecksetzen?')\"><input type='hidden' name='player' value='{html.escape(player_name)}'><button class='danger' type='submit'>Reset</button></form>"
            if is_admin
            else ""
        )
        xray_rows.append(
            f"<tr><td>{html.escape(player_name)}</td>"
            f"<td class='{cls}'>{html.escape(str(player.get('score') or 0))}</td>"
            f"<td>{html.escape(str(player.get('hidden_hits') or 0))}</td>"
            f"<td>{html.escape(str(player.get('unknown_visibility_hits') or 0))}</td>"
            f"<td>{html.escape(str(player.get('ore_hits') or 0))}</td>"
            f"<td>{html.escape(str(player.get('last_block') or ''))}</td>"
            f"<td>{xray_action}</td></tr>"
        )
    xray_table = (
        "<table style='margin-top:12px'><thead><tr><th>Spieler</th><th>Score</th><th>Verdeckt</th><th>Stats/unklar</th><th>Erzfunde</th><th>Letzter Block</th><th>Aktion</th></tr></thead>"
        f"<tbody>{''.join(xray_rows) or '<tr><td colspan=\"7\" class=\"empty\">Noch keine Xray-Beobachtungen.</td></tr>'}</tbody></table>"
    )
    controls = (
        """
    <div style="margin-top: 14px;">
      <a class="button" href="./security/punishments">Punishments oeffnen</a>
      <a class="button" href="./security/events">Ereignisse anzeigen</a>
      <form method="post" action="./?security_action=reconcile"><button type="submit">Konfiguration pruefen</button></form>
      PLACEHOLDER_BETA
      PLACEHOLDER_VIA
      PLACEHOLDER_XRAY_IMPORT
      PLACEHOLDER_XRAY_RESET
    </div>""".replace("PLACEHOLDER_BETA", beta_button).replace("PLACEHOLDER_VIA", via_button).replace("PLACEHOLDER_XRAY_IMPORT", xray_import_button).replace("PLACEHOLDER_XRAY_RESET", xray_reset_button)
        if is_admin
        else ""
    )
    baseline_rows = []
    for player in xray.get("baseline_players") or []:
        baseline_rows.append(
            f"<tr><td>{html.escape(str(player.get('player') or ''))}</td>"
            f"<td>{html.escape(str(player.get('tracked_total') or 0))}</td>"
            f"<td>{html.escape(str(player.get('diamond_ore') or 0))}</td>"
            f"<td>{html.escape(str(player.get('deepslate_diamond_ore') or 0))}</td>"
            f"<td>{html.escape(str(player.get('ancient_debris') or 0))}</td>"
            f"<td>{html.escape(str(player.get('gold_ore') or 0))}</td></tr>"
        )
    baseline_table = (
        "<table style='margin-top:12px'><thead><tr><th>Baseline-Spieler</th><th>Getrackt</th><th>Diamond</th><th>Deep Diamond</th><th>Ancient Debris</th><th>Gold</th></tr></thead>"
        f"<tbody>{''.join(baseline_rows)}</tbody></table>"
        if baseline_rows and not xray_rows
        else ""
    )
    stats_dirs = ", ".join(xray.get("stats_dirs") or [xray.get("stats_dir") or ""])
    rules = xray.get("rules") if isinstance(xray.get("rules"), dict) else {}
    rule_blocks = rules.get("blocks") if isinstance(rules.get("blocks"), dict) else {}
    rule_rows = []
    for block, rule in rule_blocks.items():
        if not isinstance(rule, dict):
            continue
        block_id = str(block).replace("minecraft:", "")
        rule_rows.append(
            f"<tr><td><code>{html.escape(block_id)}</code></td>"
            f"<td><input type='checkbox' name='xray_enabled_{html.escape(block_id)}' {'checked' if rule.get('enabled', True) else ''}></td>"
            f"<td><input type='number' min='0' max='50' name='xray_weight_{html.escape(block_id)}' value='{html.escape(str(rule.get('weight', 0)))}'></td></tr>"
        )
    xray_rules_form = (
        f"""
    <form method="post" action="./?security_action=xray_rules" style="margin-top:14px">
      <h3>Xray-Score-Regeln</h3>
      <div class="grid">
        <label><span>Zeitfenster Minuten</span><input type="number" min="5" max="240" name="window_minutes" value="{html.escape(str(rules.get('window_minutes') or xray.get('window_minutes') or 20))}"></label>
        <label><span>Alarm-Schwelle</span><input type="number" min="10" max="500" name="alert_threshold" value="{html.escape(str(rules.get('alert_threshold') or xray.get('threshold') or 120))}"></label>
        <label><span>RCON-Cooldown Sekunden</span><input type="number" min="30" max="3600" name="alert_cooldown_seconds" value="{html.escape(str(rules.get('alert_cooldown_seconds') or xray.get('alert_cooldown_seconds') or 300))}"></label>
      </div>
      <table style="margin-top:12px"><thead><tr><th>Material</th><th>Aktiv</th><th>Punkte</th></tr></thead><tbody>{''.join(rule_rows)}</tbody></table>
      <button type="submit">Xray-Regeln speichern</button>
    </form>"""
        if is_admin and rule_rows
        else ""
    )
    moderation_panel = ""
    if show_moderation:
        known_players = player_intelligence(status, options)
        moderation_rows = []
        for player in known_players:
            name = str(player.get("name") or "")
            if not name:
                continue
            quoted = quote(name)
            state = str(player.get("status") or "offline")
            kick_button = (
                f"<form method='post' action='./player_action?action=kick&player={quoted}'><input type='hidden' name='return_tab' value='security'><button type='submit'>Kick</button></form>"
                if state.startswith("online")
                else ""
            )
            ban_button = (
                f"<form method='post' action='./player_action?action=ban&player={quoted}' onsubmit=\"return confirm('Spieler wirklich bannen?')\"><input type='hidden' name='return_tab' value='security'><button class='danger' type='submit'>Ban</button></form>"
                if "banned" not in state
                else ""
            )
            unban_button = (
                f"<form method='post' action='./player_action?action=unban&player={quoted}'><input type='hidden' name='return_tab' value='security'><button type='submit'>Unban</button></form>"
                if "banned" in state
                else ""
            )
            moderation_rows.append(
                f"<tr><td>{html.escape(name)}</td><td>{html.escape(state)}</td><td>{kick_button}{ban_button}{unban_button}</td></tr>"
            )
        banned_rows = []
        for player in banned_players():
            quoted = quote(player)
            banned_rows.append(
                f"<tr><td>{html.escape(player)}</td><td><form method='post' action='./player_action?action=unban&player={quoted}'><input type='hidden' name='return_tab' value='security'><button type='submit'>Unban</button></form></td></tr>"
            )
        moderation_panel = f"""
    <h3>Security-Moderation</h3>
    <table><thead><tr><th>Spieler</th><th>Status</th><th>Aktionen</th></tr></thead><tbody>{''.join(moderation_rows) or "<tr><td colspan='3' class='empty'>Keine Spieler bekannt.</td></tr>"}</tbody></table>
    <h3>Banliste</h3>
    <table><thead><tr><th>Spieler</th><th>Aktion</th></tr></thead><tbody>{''.join(banned_rows) or "<tr><td colspan='2' class='empty'>Keine Spieler gebannt.</td></tr>"}</tbody></table>"""
    return f"""
  <div class="panel">
    <h2>Security Center</h2>
    <div class="grid">
      <div class="metric"><div class="label">Gesamtstatus</div><div class="value {overall_class}">{overall_text}</div></div>
      <div class="metric"><div class="label">Paper Anti-Xray</div><div class="value {status_class(bool(anti.get('configured')), bool(anti.get('warnings')), not anti.get('requested'))}">{anti_text}</div></div>
      <div class="metric"><div class="label">Anti-Xray-Modus</div><div class="value">{html.escape(str(anti.get('engine_mode') or options.get('anti_xray_engine_mode') or 2))}</div></div>
      <div class="metric"><div class="label">Grim AntiCheat</div><div class="value {grim_class}">{grim_text}</div></div>
      <div class="metric"><div class="label">Grim-Version</div><div class="value">{html.escape(str(grim.get('version') or grim.get('latest_version') or 'unbekannt'))}</div></div>
      <div class="metric"><div class="label">Plugin erkannt</div><div class="value">{'Ja' if grim.get('plugin_discovered') else 'Nein' if grim.get('plugin_discovered') is False else 'Unbekannt'}</div></div>
      <div class="metric"><div class="label">Cheatpruefung</div><div class="value {'good' if grim.get('healthy') else 'warning' if grim.get('healthy') is False else 'pending'}">{'Aktiv' if grim.get('healthy') else 'Nicht aktiv' if grim.get('healthy') is False else 'Unbekannt'}</div></div>
      <div class="metric"><div class="label">PacketManager</div><div class="value">{'Aktiv' if grim.get('packet_manager_active') else 'Fehlgeschlagen' if grim.get('packet_manager_active') is False else 'Unbekannt'}</div></div>
      <div class="metric"><div class="label">Grim-Kommandos</div><div class="value">{'Registriert' if grim.get('commands_registered') else 'Fehlgeschlagen' if grim.get('commands_registered') is False else 'Unbekannt'}</div></div>
      <div class="metric"><div class="label">Punishment-Regeln</div><div class="value {status_class(bool(punishments.get('valid')), bool(punishments.get('warnings')), not punishments.get('managed'))}">{punish_text}</div></div>
      <div class="metric"><div class="label">Oeffentliche Meldungen</div><div class="value">{'Aktiv' if punishments.get('public_alerts_detected') else 'Nicht erkannt'}</div></div>
      <div class="metric"><div class="label">Automatischer Kick</div><div class="value">{'Aktiv' if punishments.get('kick_actions_detected') else 'Nicht erkannt'}</div></div>
      <div class="metric"><div class="label">Ereignisse</div><div class="value">{html.escape(str(events.get('stored_entries', 0)))}</div></div>
      <div class="metric"><div class="label">Xray-Verdacht</div><div class="value">{html.escape(str(xray.get('tracked_players', 0)))} Spieler</div></div>
    </div>
    <p class="hint">Paper Anti-Xray erzeugt keine Cheat-Warnungen. Es verfaelscht die an Clients uebertragenen versteckten Bloecke.</p>
    {f"<p class='hint'>Aktive Welt: <code>{html.escape(str(anti.get('active_world') or 'unbekannt'))}</code>; wirksame Datei: <code>{html.escape(', '.join(anti.get('config_files') or []))}</code></p>" if anti else ""}
    {f"<p class='hint'>Ursache: {html.escape(str(grim.get('runtime_error')))}</p>" if grim.get('runtime_error') else ""}
    {f"<p class='hint'>Neueste verfuegbare Grim-Version: {html.escape(str(grim.get('latest_available_version')))} ({html.escape(str(grim.get('latest_available_channel') or 'stable'))}). Stable bleibt Standard.</p>" if grim.get('latest_available_version') else ""}
    <p class="hint">Xray/Yray wird nicht direkt als Clientmod bewiesen. Der Score bewertet auffaellige Erz- und Ancient-Debris-Funde als Cheatverdacht.</p>
    <p class="hint">Datenquelle: {'Minecraft-Stats aktiv' if xray.get('stats_polling') else 'API/Bridge wartet auf Beobachtungen'}{f"; letzter Stats-Scan: {html.escape(str(xray.get('last_stats_scan')))}" if xray.get('last_stats_scan') else ""}; Stats-Dateien: {html.escape(str(xray.get('last_stats_files_scanned') or 0))}; getrackte Erz-Zaehler: {html.escape(str(xray.get('last_stats_tracked_total') or 0))}; Pfade: <code>{html.escape(stats_dirs or 'keine')}</code></p>
    {xray_table}
    {baseline_table}
    {moderation_panel}
    {xray_rules_form}
    {f"<p class='hint'>{html.escape(str(xray.get('warning')))}</p>" if xray.get('warning') else ""}
    {f"<p class='hint'>ViaVersion-Konflikt: {html.escape(str(via.get('warning')))}</p>" if via.get('warning') else ""}
    {f"<p class='hint'>{html.escape(warning)}</p>" if warning else ""}
    {f"<p class='hint'>{html.escape(str(security.get('error')))}</p>" if security.get('error') else ""}
    {controls}
  </div>"""


def render_security_punishments_page(message="", is_admin=False):
    security = load_security_module()
    document = security.load_punishments(security.data_paths(DATA_DIR))
    raw = html.escape(document.get("raw") or "Punishments:\n")
    sha = html.escape(str((document.get("revision") or {}).get("sha256") or ""))
    categories = document.get("categories") or []
    rows = []
    for category in categories:
        checks = ", ".join(str(item) for item in category.get("checks", []))
        commands = category.get("commands", [])
        rows.append(
            f"<tr><td>{html.escape(category.get('name', ''))}</td><td>{html.escape(checks)}</td><td>{len(commands)}</td><td><code>{html.escape('; '.join(str(item) for item in commands[:3]))}</code></td></tr>"
        )
    table = "\n".join(rows) or "<tr><td colspan='4' class='empty'>Keine Kategorien gefunden.</td></tr>"
    warnings = document.get("warnings") or document.get("errors") or []
    save_controls = (
        f"""
    <form method="post" action="./punishments/save">
      <input type="hidden" name="expected_sha" value="{sha}">
      <label><span>YAML-Expertenmodus</span><textarea name="yaml" rows="24">{raw}</textarea></label>
      <button type="submit">Speichern</button>
    </form>"""
        if is_admin
        else "<p class='hint'>Speichern ist nur im Adminmodus verfuegbar.</p>"
    )
    return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Grim Punishments</title>{base_style()}</head><body>
  <h1>Grim Punishments</h1>
  <p><a class="button" href="../">Zurueck</a></p>
  {f"<div class='message'>{html.escape(message)}</div>" if message else ""}
  <div class="panel">
    <h2>Regel-Editor</h2>
    <table><thead><tr><th>Kategorie</th><th>Checks</th><th>Aktionen</th><th>Auszug</th></tr></thead><tbody>{table}</tbody></table>
    {''.join(f"<p class='hint'>{html.escape(str(item))}</p>" for item in warnings)}
  </div>
  <div class="panel">
    {save_controls}
  </div>
</body></html>"""


def render_security_events_page():
    security = load_security_module()
    events = security.get_security_events(security.data_paths(DATA_DIR), 200)
    rows = []
    for event in events:
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(event.get('timestamp') or ''))}</td>"
            f"<td>{html.escape(str(event.get('player') or ''))}</td>"
            f"<td>{html.escape(str(event.get('check') or ''))}</td>"
            f"<td>{html.escape(str(event.get('violation_level') or ''))}</td>"
            f"<td>{html.escape(str(event.get('action') or ''))}</td>"
            f"<td>{html.escape(str(event.get('verbose') or event.get('raw') or ''))}</td>"
            "</tr>"
        )
    table = "\n".join(rows) or "<tr><td colspan='6' class='empty'>Noch keine Security-Ereignisse gespeichert.</td></tr>"
    return f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Security Ereignisse</title>{base_style()}</head><body>
  <h1>Security Ereignisse</h1>
  <p><a class="button" href="../">Zurueck</a></p>
  <div class="panel">
    <table><thead><tr><th>Zeit</th><th>Spieler</th><th>Check</th><th>VL</th><th>Aktion</th><th>Details</th></tr></thead><tbody>{table}</tbody></table>
  </div>
</body></html>"""


def render_security_alerts_panel(status, options, is_admin=False):
    security = load_security_module()
    overview = security.security_overview_status(options, security.data_paths(DATA_DIR))
    rows = []
    for event in overview.get("alerts") or []:
        source = event.get("source_type") or ("xray" if event.get("check") == "XraySuspicion" else event.get("source") or "")
        player = str(event.get("player") or "")
        details = event.get("details") if isinstance(event.get("details"), dict) else {}
        detail_text = ", ".join(f"{key}={value}" for key, value in details.items()) or str(event.get("verbose") or event.get("raw") or "")
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(event.get('timestamp') or ''))}</td>"
            f"<td>{html.escape(player)}</td>"
            f"<td>{html.escape(str(source))}</td>"
            f"<td>{html.escape(str(event.get('check') or event.get('category') or ''))}</td>"
            f"<td>{html.escape(str(event.get('score_delta') if event.get('score_delta') is not None else event.get('violation_level') or 0))}</td>"
            f"<td>{html.escape(str(event.get('security_score_current') or ''))}</td>"
            f"<td>{html.escape(str(event.get('severity') or '-'))}</td>"
            f"<td>{html.escape(str(event.get('confidence') or '-'))}</td>"
            f"<td>{html.escape(str(event.get('status') or 'open'))}</td>"
            f"<td>{html.escape(detail_text[:240])}</td>"
            f"<td><a class='button' href='./?tab=players&player={quote(player)}'>Spieler</a></td>"
            "</tr>"
        )
    table = "\n".join(rows) or "<tr><td colspan='11' class='empty'>Noch keine Security-Alerts.</td></tr>"
    return f"""
  <h1>Alerts</h1>
  <div class="panel">
    <table>
      <thead><tr><th>Zeit</th><th>Spieler</th><th>Quelle</th><th>Check</th><th>Delta/VL</th><th>Security</th><th>Severity</th><th>Confidence</th><th>Status</th><th>Details</th><th>Aktion</th></tr></thead>
      <tbody>{table}</tbody>
    </table>
  </div>"""


def render_kickconfig_panel(status, options, is_admin=False, selected_combination=""):
    security = load_security_module()
    payload = security.autokick_status(options, security.data_paths(DATA_DIR))
    config = payload.get("config") or {}
    combinations = payload.get("combinations") or []
    disabled = "" if is_admin else " disabled"
    global_form = f"""
  <div class="panel">
    <h1>Kickconfig</h1>
    <form method="post" action="./?security_action=autokick_global" class="config-form">
      <div class="form-grid">
        <label><span>Automatische Kicks</span><select name="enabled"{disabled}>
          <option value="false"{' selected' if not config.get('enabled') else ''}>Aus</option>
          <option value="true"{' selected' if config.get('enabled') else ''}>Ein</option>
        </select></label>
        <label><span>Kombinationsfenster Sekunden</span><input type="number" min="5" max="300" name="combination_window_seconds" value="{html.escape(str(config.get('combination_window_seconds') or 30))}"{disabled}></label>
        <label><span>Finalisierung nach Ruhezeit</span><input type="number" min="1" max="60" name="combination_settle_seconds" value="{html.escape(str(config.get('combination_settle_seconds') or 5))}"{disabled}></label>
        <label><span>Standard-Cooldown Sekunden</span><input type="number" min="0" max="86400" name="default_cooldown_seconds" value="{html.escape(str(config.get('default_cooldown_seconds') or 300))}"{disabled}></label>
      </div>
      <button type="submit"{disabled}>Globale Kickconfig speichern</button>
    </form>
    <p class="hint">Deny by default: Hohe Grim-, Xray- oder Security-Scores loesen niemals allein einen Kick aus. Kicks brauchen den globalen Schalter und eine explizit aktivierte Kombinationsregel.</p>
  </div>"""
    rows = []
    detail = ""
    for item in combinations:
        key = str(item.get("key") or "")
        rule = item.get("rule") if isinstance(item.get("rule"), dict) else {}
        if selected_combination and selected_combination == key:
            detail = render_kickconfig_detail(item, is_admin)
        rows.append(
            f"<tr><td><a class='button' href='./?tab=kickconfig&combo={quote(key)}'>{html.escape(str(item.get('label') or key))}</a></td>"
            f"<td>{html.escape(str(item.get('occurrence_count') or 0))}</td>"
            f"<td>{html.escape(str(item.get('affected_players') or 0))}</td>"
            f"<td>{html.escape(str(item.get('last_confidence') or '-'))}</td>"
            f"<td>{'Ein' if rule.get('autokick') else 'Aus'}</td>"
            f"<td>{'Ein' if rule.get('enabled', True) else 'Aus'}</td>"
            f"<td>{html.escape(str(rule.get('match_mode') or 'exact'))}</td>"
            f"<td>{html.escape(str(rule.get('rcon_alert_target') or 'off'))}</td>"
            f"<td>{html.escape(str(rule.get('cooldown_seconds') or 0))}</td>"
            f"<td>{html.escape(str(item.get('last_kick') or '-'))}</td></tr>"
        )
    actions = (
        """
  <div class="panel">
    <form method="post" action="./?security_action=autokick_disable_all" onsubmit="return confirm('Alle Autokick-Regeln deaktivieren?')"><button class="danger" type="submit">Alle Autokick-Regeln deaktivieren</button></form>
    <form method="post" action="./?security_action=autokick_reset_all_stats" onsubmit="return confirm('Alle Kombinationsstatistiken zuruecksetzen? Regeln bleiben erhalten.')"><button class="warning" type="submit">Alle Statistiken zuruecksetzen</button></form>
  </div>"""
        if is_admin
        else ""
    )
    table = "\n".join(rows) or "<tr><td colspan='10' class='empty'>Noch keine Grim-Kombinationen gelernt.</td></tr>"
    return f"""
  {global_form}
  {actions}
  <div class="panel">
    <h2>Grim-Kombinationen</h2>
    <table><thead><tr><th>Kombination</th><th>Auftreten</th><th>Spieler</th><th>Confidence</th><th>Autokick</th><th>Regel</th><th>Match</th><th>RCON</th><th>Cooldown</th><th>Letzter Kick</th></tr></thead><tbody>{table}</tbody></table>
  </div>
  {detail}"""


def render_kickconfig_detail(item, is_admin=False):
    key = str(item.get("key") or "")
    rule = item.get("rule") if isinstance(item.get("rule"), dict) else {}
    counts = item.get("confidence_counts") if isinstance(item.get("confidence_counts"), dict) else {}
    disabled = "" if is_admin else " disabled"
    player_text = ",".join(rule.get("rcon_alert_players") or [])
    weak_checks = all((part in {"GroundSpoof", "Simulation", "TickTimer", "Timer", "BadPackets"} for part in key.split("|") if part))
    warning = "<p class='hint warning'>Diese Kombination enthaelt nur niedrige oder mittlere Movement-Checks. Automatischer Kick ist nicht empfohlen.</p>" if weak_checks else ""
    return f"""
  <div class="panel">
    <h2>Kombination: {html.escape(str(item.get('label') or key))}</h2>
    <div class="grid">
      <div class="metric"><div class="label">Zuerst erkannt</div><div class="value">{html.escape(str(item.get('first_seen') or '-'))}</div></div>
      <div class="metric"><div class="label">Zuletzt erkannt</div><div class="value">{html.escape(str(item.get('last_seen') or '-'))}</div></div>
      <div class="metric"><div class="label">Beobachtungen</div><div class="value">{html.escape(str(item.get('occurrence_count') or 0))}</div></div>
      <div class="metric"><div class="label">Betroffene Spieler</div><div class="value">{html.escape(str(item.get('affected_players') or 0))}</div></div>
      <div class="metric"><div class="label">Confidence low/medium/high</div><div class="value">{html.escape(str(counts.get('low', 0)))} / {html.escape(str(counts.get('medium', 0)))} / {html.escape(str(counts.get('high', 0)))}</div></div>
    </div>
    {warning}
    <form method="post" action="./?security_action=autokick_rule">
      <input type="hidden" name="key" value="{html.escape(key)}">
      <div class="form-grid">
        <label><span>Regel aktiviert</span><select name="enabled"{disabled}><option value="true"{' selected' if rule.get('enabled', True) else ''}>Ein</option><option value="false"{' selected' if not rule.get('enabled', True) else ''}>Aus</option></select></label>
        <label><span>Automatischer Kick</span><select name="autokick"{disabled}><option value="false"{' selected' if not rule.get('autokick') else ''}>Aus</option><option value="true"{' selected' if rule.get('autokick') else ''}>Ein</option></select></label>
        <label><span>Uebereinstimmung</span><select name="match_mode"{disabled}><option value="exact"{' selected' if rule.get('match_mode') == 'exact' else ''}>exact</option><option value="contains"{' selected' if rule.get('match_mode') == 'contains' else ''}>contains</option></select></label>
        <label><span>Minimale Confidence</span><select name="minimum_confidence"{disabled}><option value="low"{' selected' if rule.get('minimum_confidence') == 'low' else ''}>low</option><option value="medium"{' selected' if rule.get('minimum_confidence') == 'medium' else ''}>medium</option><option value="high"{' selected' if rule.get('minimum_confidence') == 'high' else ''}>high</option></select></label>
        <label><span>False-Positive-Kontext blockiert</span><select name="block_on_false_positive_context"{disabled}><option value="true"{' selected' if rule.get('block_on_false_positive_context', True) else ''}>Ein</option><option value="false"{' selected' if not rule.get('block_on_false_positive_context', True) else ''}>Aus</option></select></label>
        <label><span>RCON-Alert</span><select name="rcon_alert_target"{disabled}><option value="off"{' selected' if rule.get('rcon_alert_target') == 'off' else ''}>off</option><option value="all"{' selected' if rule.get('rcon_alert_target') == 'all' else ''}>all</option><option value="ops"{' selected' if rule.get('rcon_alert_target') == 'ops' else ''}>ops</option><option value="named_players"{' selected' if rule.get('rcon_alert_target') == 'named_players' else ''}>named_players</option></select></label>
        <label><span>RCON-Spieler</span><input name="rcon_alert_players" value="{html.escape(player_text)}"{disabled}></label>
        <label><span>Cooldown Sekunden</span><input type="number" min="0" max="86400" name="cooldown_seconds" value="{html.escape(str(rule.get('cooldown_seconds') or 300))}"{disabled}></label>
      </div>
      <button type="submit"{disabled} onclick="if (this.form.autokick.value === 'true') return confirm('Automatischen Kick fuer diese Kombination aktivieren? Globaler Autokick muss zusaetzlich eingeschaltet sein.');">Regel speichern</button>
    </form>
    <div style="margin-top:12px">
      <form method="post" action="./?security_action=autokick_reset_stats"><input type="hidden" name="key" value="{html.escape(key)}"><button class="warning" type="submit"{disabled}>Statistik zuruecksetzen</button></form>
      <form method="post" action="./?security_action=autokick_reset_rule"><input type="hidden" name="key" value="{html.escape(key)}"><button class="warning" type="submit"{disabled}>Regel zuruecksetzen</button></form>
      <form method="post" action="./?security_action=autokick_delete"><input type="hidden" name="key" value="{html.escape(key)}"><button class="danger" type="submit"{disabled}>Kombination loeschen</button></form>
    </div>
  </div>"""


def render_player_intelligence_panel(status, options, selected_player="", is_admin=False, sort_key="name", direction="asc"):
    sort_key = str(sort_key or "name").lower()
    direction = str(direction or "asc").lower()
    players = sorted_player_intelligence(status, options, sort_key, direction)
    selected_player = str(selected_player or "").strip()
    selected = None
    rows = []
    def sort_link(key, label):
        next_direction = "asc"
        if sort_key == key and direction != "desc":
            next_direction = "desc"
        active = " *" if sort_key == key else ""
        return f"<a href='./?tab=players&sort={key}&dir={next_direction}'>{html.escape(label + active)}</a>"
    for player in players:
        if selected_player and player["name"].lower() == selected_player.lower():
            selected = player
        state = str(player.get("status") or "offline")
        cls = "good" if state.startswith("online") else "warning" if "banned" in state else "muted"
        checks = ", ".join(f"{name} ({count})" for name, count in player.get("top_checks", [])[:3]) or "-"
        rows.append(
            f"<tr><td><a class='button' href='./?tab=players&player={quote(player['name'])}'>{html.escape(player['name'])}</a></td>"
            f"<td class='{cls}'>{html.escape(state)}</td>"
            f"<td>{html.escape(str(player.get('last_logon') or '-'))}</td>"
            f"<td>{html.escape(str(player.get('play_time') or '0m'))}</td>"
            f"<td>{html.escape(str(player.get('current_security_score') or 0))}</td>"
            f"<td>{html.escape(str(player.get('max_security_score') or 0))}</td>"
            f"<td>{html.escape(str(player.get('xray_score_current') or 0))} / {html.escape(str(player.get('xray_score_max') or 0))}</td>"
            f"<td>{html.escape(str(player.get('grim_score_current') or 0))} / {html.escape(str(player.get('grim_score_max') or 0))}</td>"
            f"<td>{html.escape(checks)}</td>"
            f"<td>{html.escape(str(player.get('client') or 'unbekannt'))}</td></tr>"
        )
    table = "\n".join(rows) or "<tr><td colspan='10' class='empty'>Noch keine Spieler bekannt.</td></tr>"
    detail = ""
    if selected:
        event_rows = []
        for event in selected.get("events", [])[:20]:
            event_rows.append(
                f"<tr><td>{html.escape(str(event.get('timestamp') or ''))}</td>"
                f"<td>{html.escape(str(event.get('check') or event.get('category') or ''))}</td>"
                f"<td>{html.escape(str(event.get('violation_level') or 0))}</td>"
                f"<td>{html.escape(str(event.get('action') or ''))}</td>"
                f"<td>{html.escape(str(event.get('verbose') or ''))}</td></tr>"
            )
        mined_rows = [
            f"<tr><td><code>{html.escape(str(block).replace('minecraft:', ''))}</code></td><td>{html.escape(str(count))}</td></tr>"
            for block, count in selected.get("top_mined", [])[:20]
        ]
        cheat_rows = []
        for check, count in selected.get("top_checks", []):
            latest = next((event.get("timestamp") for event in selected.get("events", []) if (event.get("check") or event.get("category")) == check), "")
            cheat_rows.append(f"<tr><td>{html.escape(str(check))}</td><td>{html.escape(str(count))}</td><td>{html.escape(str(latest or '-'))}</td></tr>")
        def event_summary(event):
            if not isinstance(event, dict) or not event:
                return "-"
            detail = str(event.get("verbose") or event.get("check") or event.get("category") or "")
            return f"{event.get('timestamp') or ''} {detail}".strip()

        reset = (
            f"<form method='post' action='./?security_action=xray_reset_player' onsubmit=\"return confirm('Xray-Score fuer {html.escape(selected['name'])} zuruecksetzen?')\"><input type='hidden' name='player' value='{html.escape(selected['name'])}'><button class='danger' type='submit'>Xray-Score zuruecksetzen</button></form>"
            if is_admin
            else ""
        )
        grim_reset = (
            f"<form method='post' action='./?security_action=grim_reset_player' onsubmit=\"return confirm('Grim-Score fuer {html.escape(selected['name'])} zuruecksetzen?')\"><input type='hidden' name='player' value='{html.escape(selected['name'])}'><input type='hidden' name='target' value='both'><button class='danger' type='submit'>Grim-Score zuruecksetzen</button></form>"
            if is_admin
            else ""
        )
        security_reset = (
            f"<form method='post' action='./?security_action=security_reset_player' onsubmit=\"return confirm('Alle Security-Scores fuer {html.escape(selected['name'])} zuruecksetzen?')\"><input type='hidden' name='player' value='{html.escape(selected['name'])}'><input type='hidden' name='target' value='both'><button class='danger' type='submit'>Alle Scores zuruecksetzen</button></form>"
            if is_admin
            else ""
        )
        reset_max = (
            f"<form method='post' action='./?security_action=max_score_reset_player' onsubmit=\"return confirm('Max-Score fuer {html.escape(selected['name'])} zuruecksetzen?')\"><input type='hidden' name='player' value='{html.escape(selected['name'])}'><button class='warning' type='submit'>Max-Score zuruecksetzen</button></form>"
            if is_admin
            else ""
        )
        detail = f"""
  <div class="panel">
    <h2>Spielerakte: {html.escape(selected['name'])}</h2>
    <div class="grid">
      <div class="metric"><div class="label">Status</div><div class="value">{html.escape(str(selected.get('status') or 'offline'))}</div></div>
      <div class="metric"><div class="label">Last Logon</div><div class="value">{html.escape(str(selected.get('last_logon') or '-'))}</div></div>
      <div class="metric"><div class="label">Onlinezeit</div><div class="value">{html.escape(str(selected.get('play_time') or '0m'))}</div></div>
      <div class="metric"><div class="label">Aktueller Security Score</div><div class="value">{html.escape(str(selected.get('current_security_score') or 0))}</div></div>
      <div class="metric"><div class="label">Max Security Score</div><div class="value">{html.escape(str(selected.get('max_security_score') or 0))}</div></div>
      <div class="metric"><div class="label">Xray aktuell / max</div><div class="value">{html.escape(str(selected.get('xray_score_current') or 0))} / {html.escape(str(selected.get('xray_score_max') or 0))}</div></div>
      <div class="metric"><div class="label">Grim aktuell / max</div><div class="value">{html.escape(str(selected.get('grim_score_current') or 0))} / {html.escape(str(selected.get('grim_score_max') or 0))}</div></div>
      <div class="metric"><div class="label">Client/Version</div><div class="value">{html.escape(str(selected.get('client') or 'unbekannt'))}</div></div>
      <div class="metric"><div class="label">Mined Blocks</div><div class="value">{html.escape(str(selected.get('mined_total') or 0))}</div></div>
      <div class="metric"><div class="label">Letztes Security Event</div><div class="value">{html.escape(event_summary(selected.get('last_security_event')))}</div></div>
      <div class="metric"><div class="label">Letztes Grim Event</div><div class="value">{html.escape(event_summary(selected.get('last_grim_event')))}</div></div>
      <div class="metric"><div class="label">Letztes Xray Event</div><div class="value">{html.escape(event_summary(selected.get('last_xray_event')))}</div></div>
      <div class="metric"><div class="label">Letzte Kombination</div><div class="value">{html.escape(str((selected.get('last_combination') or {}).get('label') or '-'))}</div></div>
      <div class="metric"><div class="label">Letzte Kick-Entscheidung</div><div class="value">{html.escape(str(((selected.get('last_combination') or {}).get('decision') or {}).get('reason') or '-'))}</div></div>
    </div>
    <div style="margin-top:12px">{reset}{grim_reset}{reset_max}{security_reset}<a class="button" href="./?tab=alerts&player={quote(selected['name'])}">Alle Security-Ereignisse anzeigen</a></div>
    <h3>Erkannte Cheats / Checks</h3>
    <table><thead><tr><th>Check</th><th>Anzahl</th><th>Zuletzt</th></tr></thead><tbody>{''.join(cheat_rows) or "<tr><td colspan='3' class='empty'>Keine Checks gefunden.</td></tr>"}</tbody></table>
    <h3>Mined Materials / Blocks</h3>
    <table><thead><tr><th>Block</th><th>Anzahl</th></tr></thead><tbody>{''.join(mined_rows) or "<tr><td colspan='2' class='empty'>Keine Mining-Stats gefunden.</td></tr>"}</tbody></table>
    <h3>Security-Timeline</h3>
    <table><thead><tr><th>Zeit</th><th>Check</th><th>Score/VL</th><th>Aktion</th><th>Details</th></tr></thead><tbody>{''.join(event_rows) or "<tr><td colspan='5' class='empty'>Keine Ereignisse gefunden.</td></tr>"}</tbody></table>
  </div>"""
    profile_panel = render_challenge_profiles_panel(status, options, is_admin)
    return f"""
  <div class="panel">
    <h2>Spieler</h2>
    <table>
      <thead><tr><th>{sort_link('name', 'Spieler')}</th><th>{sort_link('status', 'Status')}</th><th>{sort_link('last_logon', 'Last Logon')}</th><th>{sort_link('online_time', 'Onlinezeit')}</th><th>{sort_link('current_score', 'Security aktuell')}</th><th>{sort_link('max_score', 'Security max')}</th><th>Xray aktuell/max</th><th>Grim aktuell/max</th><th>Regelverstoesse</th><th>Client</th></tr></thead>
      <tbody>{table}</tbody>
    </table>
  </div>
  {detail}
  {profile_panel}"""


def render_challenge_profiles_panel(status, options, is_admin=False):
    challenge = load_challenge_module()
    overview = challenge_overview(status, options)
    profiles = overview.get("profiles") or []
    all_accounts = []
    for profile in profiles:
        for account in profile.get("accounts") or []:
            all_accounts.append((profile, account))
    account_options = []
    for profile, account in all_accounts:
        key = account.get("key") or challenge.account_key(account)
        label = f"{account.get('platform', 'java')} · {account.get('name') or account.get('server_name')} · {profile.get('display_name')}"
        account_options.append(
            f"<label class='check'><input type='checkbox' name='account_{html.escape(key)}' value='{html.escape(key)}'><span>{html.escape(label)}</span></label>"
        )
    profile_cards = []
    for profile in profiles:
        account_rows = []
        for account in profile.get("accounts") or []:
            key = account.get("key") or challenge.account_key(account)
            platform = "Bedrock" if account.get("platform") == "bedrock" else "Java"
            unlink = (
                f"<form method='post' action='./challenge_action?action=unlink_account' onsubmit=\"return confirm('Account wirklich vom Profil trennen?')\">"
                f"<input type='hidden' name='account_key' value='{html.escape(key)}'><button class='warning' type='submit'>Trennen</button></form>"
                if is_admin and len(profile.get("accounts") or []) > 1
                else ""
            )
            account_rows.append(
                f"<tr><td>{html.escape(platform)}</td><td>{html.escape(str(account.get('name') or account.get('server_name') or '-'))}</td>"
                f"<td><code>{html.escape(str(account.get('uuid') or key))}</code></td><td>{unlink}</td></tr>"
            )
        tags = ", ".join(profile.get("tags") or []) or "-"
        settings = profile.get("challenge_settings") or {}
        profile_cards.append(
            f"""
      <div class="player-card">
        <div class="player-head">
          <div><h3>{html.escape(str(profile.get('display_name') or profile.get('profile_id')))}</h3><div><code>{html.escape(str(profile.get('profile_id')))}</code></div></div>
          <div class="badges"><span class="badge {'good' if settings.get('enabled', True) else 'muted'}">Challenges {'an' if settings.get('enabled', True) else 'aus'}</span></div>
        </div>
        <div class="grid">
          <div class="metric"><div class="label">Accounts</div><div class="value">{len(profile.get('accounts') or [])}</div></div>
          <div class="metric"><div class="label">Titel</div><div class="value">{html.escape(str(profile.get('current_title') or '-'))}</div></div>
          <div class="metric"><div class="label">Tags</div><div class="value">{html.escape(tags)}</div></div>
          <div class="metric"><div class="label">Geburtstag</div><div class="value">{html.escape(str(profile.get('birthday') or '-'))}</div></div>
        </div>
        <table><thead><tr><th>Plattform</th><th>Account</th><th>UUID/Key</th><th>Aktion</th></tr></thead><tbody>{''.join(account_rows)}</tbody></table>
        {render_profile_edit_form(profile) if is_admin else ''}
      </div>"""
        )
    link_form = ""
    if is_admin:
        link_form = f"""
  <div class="panel">
    <h2>Accounts verbinden</h2>
    <form method="post" action="./challenge_action?action=link_accounts" class="config-form">
      <div class="checks">{''.join(account_options) or "<span class='empty'>Noch keine Accounts erkannt.</span>"}</div>
      <div class="form-grid">
        <label><span>Profil-Anzeigename optional</span><input name="display_name" placeholder="z.B. Steve123"></label>
      </div>
      <button type="submit">Accounts verbinden</button>
    </form>
  </div>"""
    return f"""
  <div class="panel">
    <h2>Spielerprofile</h2>
    <p class="hint">Challenge-Fortschritt gehoert Profilen. Security- und Rohdaten bleiben bei den technischen Accounts.</p>
  </div>
  <div class="player-grid">{''.join(profile_cards) or "<div class='empty'>Noch keine Profile erkannt.</div>"}</div>
  {link_form}"""


def render_profile_edit_form(profile):
    settings = profile.get("challenge_settings") or {}
    return f"""
    <form method="post" action="./challenge_action?action=update_profile" class="config-form" style="margin-top:12px">
      <input type="hidden" name="profile_id" value="{html.escape(str(profile.get('profile_id')))}">
      <div class="form-grid">
        <label><span>Anzeigename</span><input name="display_name" value="{html.escape(str(profile.get('display_name') or ''))}"></label>
        <label><span>Sichtbarer Titel</span><input name="current_title" value="{html.escape(str(profile.get('current_title') or ''))}" placeholder="FoodWalker"></label>
        <label><span>Tags</span><input name="tags" value="{html.escape(','.join(profile.get('tags') or []))}"></label>
        <label><span>Geburtstag</span><input name="birthday" value="{html.escape(str(profile.get('birthday') or ''))}" placeholder="YYYY-MM-DD"></label>
      </div>
      <div class="checks">
        <label class="check"><input type="checkbox" name="enabled" value="true"{' checked' if settings.get('enabled', True) else ''}><span>Challenges aktiv</span></label>
        <label class="check"><input type="checkbox" name="external_progress_enabled" value="true"{' checked' if settings.get('external_progress_enabled') else ''}><span>Externen Fortschritt erlauben</span></label>
      </div>
      <button type="submit">Profil speichern</button>
    </form>"""


def render_challenges_panel(status, options, is_admin=False, edit_challenge_id=""):
    api = load_challenge_api_module()
    paths = api.data_paths(DATA_DIR)
    tz = options.get("timezone") or "Europe/Berlin"
    overview = api.list_status(paths, tz_name=tz)
    templates = api.list_templates() + api.saved_templates(paths)
    packages = api.list_packages()
    rotation = api.rotation_status(paths, tz)
    esc = lambda value: html.escape(str(value if value is not None else ""), quote=True)
    categories = {"sammeln": "Sammeln", "laufen": "Laufen", "kampf": "Kampf", "bauen": "Bauen", "entdecken": "Entdecken"}

    def action_form(action, label, cid=""):
        return (f'<form method="post" action="./challenge_action?action={action}">'
                f'<input type="hidden" name="challenge_id" value="{esc(cid)}">'
                f'<button class="ch-link" type="submit">{label}</button></form>')

    rows = []
    running = overview["active"] + overview["scheduled"]
    for item in running:
        leader = next(iter(item["ranking"]), None)
        leading = "Noch kein Fortschritt"
        if leader:
            values = "; ".join(f'{goal["current_value"]} {goal["unit"]}' for goal in leader["objectives"])
            leading = (f'<progress max="100" value="{int(leader["percent"])}" aria-label="Fortschritt"></progress>'
                       f'<small>{esc(leader["display_name"])} {esc(values)}</small>')
        if item["status"] == "planned":
            leading = "Start: " + esc(item["start_local"] or "sofort")
        actions = ""
        if is_admin:
            if item["status"] in {"active", "paused"}:
                actions += action_form("resume" if item["status"] == "paused" else "pause", "Fortsetzen" if item["status"] == "paused" else "Pausieren", item["challenge_id"])
            actions += action_form("duplicate", "Duplizieren", item["challenge_id"])
            actions += action_form("cancel" if item["status"] == "planned" else "complete", "Beenden", item["challenge_id"])
        rows.append(f'''<tr><td><b>{esc(item['name'])}</b><small>{esc(item['difficulty'])} · {esc(categories.get(item['category'], item['category']))}{' · pausiert' if item['status'] == 'paused' else ''}</small></td>
          <td>{esc('; '.join(goal['text'] for goal in item['objectives']))}</td><td>{leading}</td>
          <td>{esc(item['end_text'])}</td><td>{esc(item['reward_text'])}</td>{'<td class="ch-actions">' + actions + '</td>' if is_admin else ''}</tr>''')
    if not rows:
        rows.append(f'<tr><td colspan="{6 if is_admin else 5}">Keine laufenden Challenges.</td></tr>')
    filters = '<button type="button" class="ch-filter" data-category="" aria-pressed="true">Alle</button>'
    filters += ''.join(f'<button type="button" class="ch-filter" data-category="{key}" aria-pressed="false">{label}</button>' for key, label in categories.items())
    template_rows = []
    for template in templates:
        start = f'<a class="ch-link" href="./?tab=challenges&amp;edit_challenge={quote(template["id"], safe="") }#challenge-start">→ Starten</a>' if is_admin else ""
        template_rows.append(f'<div data-template-category="{esc(template["category"])}">{esc(template["name"])} · {esc(template["difficulty"])} · {esc(template["duration_text"])} {start}</div>')
    package_rows = []
    for package in packages:
        description = "jede Woche eine neue" if package["id"] == "dauerrotation" else f'{len(package["templates"])} Challenges parallel, {package["duration_text"]}'
        controls = ""
        name = esc(package["name"])
        if is_admin:
            if package["id"] == "dauerrotation" and rotation["enabled"]:
                controls = action_form("stop_rotation", "Beenden")
            else:
                name = (f'<button class="ch-link" type="submit" form="challenge-package-form" name="package_id" value="{esc(package["id"])}" aria-label="{esc(package["name"])} starten">{esc(package["name"])}</button>')
        if package["id"] == "dauerrotation" and rotation["enabled"]:
            description += " · Nächster Start: " + rotation["next_local"]
        package_rows.append(f'<div class="ch-package"><b>{name}</b> · {esc(description)}{controls}</div>')
    package_start = ('<form id="challenge-package-form" method="post" action="./challenge_action?action=start_package">'
                     '<label>Start <input type="datetime-local" name="start_local" aria-label="Paketstart in lokaler Zeit"></label></form>') if is_admin else ""
    builder = ""
    if is_admin:
        source_id = edit_challenge_id or "weitwanderer"
        try:
            builder = render_challenge_builder(api, paths, source_id, tz)
        except ValueError as exc:
            builder = f'<div class="ch-card">{esc(exc)}</div>'
    controls = '<div class="ch-top-actions"><a class="button" href="#challenge-templates">+ Aus Vorlage starten</a><a class="button" href="#challenge-packages">Paket starten</a></div>' if is_admin else ""
    # Scope every rule to this tab: other tabs retain their existing appearance.
    return f'''<section class="challenge-ui">
<style>
.challenge-ui{{--ch-bg:#18181f;--ch-surface:#23232d;--ch-fg:#f2f2f5;--ch-muted:#a3a5b5;--ch-border:#3a3b4a;--ch-accent:#4c6ef5;--ch-ok:#69db7c;color:var(--ch-fg);font:14px/1.45 system-ui,sans-serif}}
@media(prefers-color-scheme:light){{.challenge-ui{{--ch-bg:#f6f7f9;--ch-surface:#fff;--ch-fg:#1c1e24;--ch-muted:#5b6070;--ch-border:#d5d8df;--ch-accent:#3b5bdb;--ch-ok:#2b8a3e}}}}
.challenge-ui .ch-heading,.challenge-ui .ch-title{{display:flex;justify-content:space-between;align-items:center;gap:8px}}
.challenge-ui .ch-heading{{padding:16px}}.challenge-ui h1{{font-size:18px;margin:0}}
.challenge-ui .ch-title span{{color:var(--ch-accent);font-size:12px}}
.challenge-ui .ch-card{{padding:14px;margin:0 16px 16px;border:2px dashed var(--ch-accent);border-radius:8px;background:var(--ch-surface)}}
.challenge-ui .ch-columns{{display:flex;gap:16px;margin:0 16px 16px}}.challenge-ui .ch-columns .ch-card{{flex:1;min-width:0;margin:0}}
.challenge-ui .ch-table{{overflow-x:auto}}.challenge-ui table{{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}}
.challenge-ui th{{color:var(--ch-muted);text-align:left}}.challenge-ui td{{border-top:1px solid var(--ch-border);padding:8px}}.challenge-ui th{{padding:6px}}
.challenge-ui small{{display:block;font-size:12px;color:var(--ch-muted)}}.challenge-ui progress{{display:block;width:120px;height:8px;accent-color:var(--ch-ok)}}
.challenge-ui .ch-actions form{{display:inline}}.challenge-ui .ch-link{{background:none;border:0;padding:2px;color:var(--ch-muted);font:inherit;text-decoration:none;cursor:pointer}}
.challenge-ui .ch-actions .ch-link{{font-size:12px}}.challenge-ui .ch-actions form+form:before{{content:' · ';color:var(--ch-muted)}}
.challenge-ui .ch-filter{{border:1px solid var(--ch-border);border-radius:10px;padding:2px 8px;background:transparent;color:var(--ch-fg);font-size:12px}}
.challenge-ui .ch-filter[aria-pressed=true]{{border-color:var(--ch-accent)}}.challenge-ui .ch-filters{{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}}
.challenge-ui .ch-catalog,.challenge-ui .ch-package{{font-size:13px;line-height:1.9}}.challenge-ui .ch-catalog{{max-height:130px;overflow:auto}}
.challenge-ui input,.challenge-ui select{{color:var(--ch-fg);background:var(--ch-surface);border:1px solid var(--ch-border);padding:4px 8px;border-radius:0;max-width:100%;box-sizing:border-box}}
.challenge-ui .ch-fields{{display:flex;gap:20px;flex-wrap:wrap;margin-top:10px;font-size:13px}}.challenge-ui .ch-fields>div{{min-width:0;max-width:100%}}
.challenge-ui .ch-fields input:not([type=checkbox]){{width:160px}}.challenge-ui .ch-fields select{{width:310px}}
.challenge-ui .ch-fields label{{display:block}}.challenge-ui .ch-preview{{margin-top:10px;padding:8px;background:var(--ch-bg);border:1px solid var(--ch-border);border-radius:4px;font-size:12px}}
.challenge-ui .ch-buttons,.challenge-ui .ch-top-actions{{display:flex;gap:8px;flex-wrap:wrap}}.challenge-ui .ch-buttons{{margin-top:10px}}
.challenge-ui .ch-buttons button,.challenge-ui .ch-top-actions a{{padding:6px 14px;border:1px solid var(--ch-border);background:var(--ch-surface);color:var(--ch-fg);border-radius:4px;font-size:13px}}
.challenge-ui .ch-buttons button:first-child,.challenge-ui .ch-top-actions a:first-child{{border:0;background:var(--ch-accent);color:white}}
.challenge-ui .ch-note{{margin-top:8px;font-size:12px;color:var(--ch-muted)}}.challenge-ui [hidden]{{display:none!important}}
@media(max-width:760px){{.challenge-ui .ch-columns{{flex-direction:column}}.challenge-ui .ch-heading{{flex-wrap:wrap}}}}
</style>
<div class="ch-heading"><h1>Challenges</h1>{controls}</div>
<div class="ch-card"><div class="ch-title"><b>Laufende Challenges ({len(overview['active'])})</b><span>neu</span></div>
<div class="ch-table"><table><thead><tr><th>Challenge</th><th>Ziel</th><th>Führend</th><th>Endet</th><th>Belohnung</th>{'<th></th>' if is_admin else ''}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>
<div class="ch-note">Alle Spieler nehmen automatisch teil. OPs sind je nach Einstellung ausgeschlossen.</div></div>
<div class="ch-columns"><div class="ch-card" id="challenge-templates"><div class="ch-title"><b>Vorlagen-Katalog</b><span>neu</span></div>
<div class="ch-filters">{filters}</div><div class="ch-catalog">{''.join(template_rows)}</div><small>{len(templates)} Vorlagen</small></div>
<div class="ch-card" id="challenge-packages"><div class="ch-title"><b>Pakete (mehrere auf einmal)</b><span>neu</span></div>{''.join(package_rows)}{package_start}
<div class="ch-note">Start jetzt oder zu einem Zeitpunkt, Eingabe in lokaler Zeit ({esc(overview['timezone'])}).</div></div></div>
{builder}
<div class="ch-card"><div class="ch-title"><b>Belohnungs-Katalog</b><span>neu</span></div>
<div style="font-size:13px;margin-top:8px">Fliegen (Tage) · Items (aus Liste) · XP-Level · Titel/Präfix · Partikelspur · Ankündigung. <span class="ch-note">Keine freien Befehle.</span></div></div>
<script>
(() => {{
 const root = document.querySelector('.challenge-ui');
 root.querySelectorAll('[data-category]').forEach(button => button.addEventListener('click', () => {{
   root.querySelectorAll('[data-category]').forEach(other => other.setAttribute('aria-pressed', String(other === button)));
   root.querySelectorAll('[data-template-category]').forEach(row => row.hidden = Boolean(button.dataset.category && row.dataset.templateCategory !== button.dataset.category));
 }}));
 const form = root.querySelector('#challenge-start-form');
 if (!form) return;
 let request = 0, timer;
 const output = root.querySelector('#challenge-login-preview');
 form.addEventListener('input', () => {{
   clearTimeout(timer);
   const sequence = ++request;
   output.textContent = 'Vorschau wird aktualisiert …';
   timer = setTimeout(async () => {{
     try {{
       const response = await fetch('./challenge_action?action=preview', {{method:'POST', body:new URLSearchParams(new FormData(form))}});
       if (!response.ok) throw new Error('Vorschau nicht verfügbar.');
       const result = await response.json();
       if (sequence === request) output.textContent = result.valid ? result.login_preview : result.errors.join(' ');
     }} catch (error) {{ if (sequence === request) output.textContent = 'Vorschau nicht verfügbar. Bitte erneut versuchen.'; }}
   }}, 200);
 }});
}})();
</script></section>'''


def render_challenge_builder(api, paths, source_id, tz_name):
    model = api.form_model(paths, source_id, tz_name)
    esc = lambda value: html.escape(str(value), quote=True)
    fields = []
    defaults = {"source_id": source_id, "duration_days": str(model["duration_days"]), "reward_id": "source", "exclude_ops": "true" if model["exclude_ops"] else "false"}
    for index, goal in enumerate(model["objectives"]):
        value = goal["target_value"]
        defaults[f"target_{index}"] = str(value)
        fields.append(f'<label for="challenge-target-{index}">{esc(goal["name"])}</label><input id="challenge-target-{index}" name="target_{index}" type="number" min="1" step="1" required value="{esc(value)}"> {esc(goal["target_unit"])}')
    reward_options = ''.join(f'<option value="{esc(pool["id"])}">{esc(pool["text"])}</option>' for pool in model["reward_pools"])
    preview = api.preview_form(paths, defaults, tz_name=tz_name)
    text = preview["login_preview"] if preview["valid"] else ' '.join(preview["errors"])
    return f'''<div class="ch-card" id="challenge-start"><div class="ch-title"><b>Starten: {esc(model['name'])}</b><span>neu, nur 5 Angaben</span></div>
<form id="challenge-start-form" method="post" action="./challenge_action?action=launch">
<input type="hidden" name="source_id" value="{esc(source_id)}">
<div class="ch-fields"><div>Ziel<br>{''.join(fields)}</div>
<div><label for="challenge-duration">Dauer</label><input id="challenge-duration" name="duration_days" type="number" min="0.0007" max="365" step="any" required value="{esc(model['duration_days'])}"> Tage</div>
<div><label for="challenge-local-start">Start</label><input id="challenge-local-start" name="start_local" type="datetime-local"><small>Leer = jetzt · lokale Zeit ({esc(tz_name)})</small></div>
<div><label for="challenge-reward">Belohnung</label><select id="challenge-reward" name="reward_id">{reward_options}</select></div>
<div><label for="challenge-exclude-ops">OPs ausschließen</label><input id="challenge-exclude-ops" type="checkbox" name="exclude_ops" value="true"{' checked' if model['exclude_ops'] else ''}> ja</div></div>
<div class="ch-preview"><b>Vorschau Login-Meldung:</b> <span id="challenge-login-preview" role="status" aria-live="polite">{esc(text)}</span></div>
<div class="ch-buttons"><button type="submit">Starten</button><button type="submit" formaction="./challenge_action?action=save_template">Als Vorlage speichern</button><button type="submit" formaction="./challenge_action?action=export">Export</button></div>
</form></div>'''


def selected_attr(value, current):
    return " selected" if str(value) == str(current) else ""


def checked_attr(value):
    return " checked" if value else ""


def render_permissions_panel(status, options, is_admin=False):
    permissions = load_permissions_module()
    challenge_data = challenge_overview(status, options)
    profiles = challenge_data.get("profiles") or []
    paths = permissions.data_paths(DATA_DIR)
    overview = permissions.overview(paths, profiles)
    if not overview.get("available"):
        return """
  <h1>Spieler & Rechte</h1>
  <div class="panel">
    <h2>LuckPerms nicht verfuegbar</h2>
    <p class="hint">Gruppen- und Rechteverwaltung bleibt deaktiviert, bis LuckPerms installiert ist. Es werden keine simulierten Gruppen angezeigt.</p>
  </div>"""
    storage_hint = "" if overview.get("storage_available") else (
        "<div class='panel warning'><h2>LuckPerms YAML-Storage fehlt</h2>"
        "<p>LuckPerms wurde erkannt, aber YAML-Storage ist nicht lesbar. Gruppen koennen ueber RCON verwaltet werden; Detailanzeige und Bearbeitung bleiben eingeschraenkt.</p>"
        "<form method='post' action='./permissions_action?action=enable_yaml_storage' class='inline-controls'>"
        "<button type='submit'>YAML-Storage vorbereiten</button>"
        "</form><p class='hint'>Danach Minecraft neu starten. Bei bestehendem LuckPerms-Datenbestand ggf. vorher in LuckPerms migrieren/exportieren.</p></div>"
    )
    group_rows = []
    for group in overview.get("groups") or []:
        badges = [group.get("type", "normal")]
        if group.get("name") in {"challenge_winner", "challenge_fly"}:
            badges.append("Challenge")
        badge_html = " ".join(f"<span class='badge muted'>{html.escape(str(badge))}</span>" for badge in badges)
        group_rows.append(
            f"<tr><td><code>{html.escape(str(group.get('name')))}</code><div>{badge_html}</div></td>"
            f"<td>{html.escape(str(group.get('display_name') or group.get('name')))}</td>"
            f"<td>{html.escape(str(group.get('weight') or 0))}</td>"
            f"<td>{html.escape(', '.join(group.get('parents') or []) or '-')}</td>"
            f"<td>{html.escape(str(group.get('member_count') or 0))}</td>"
            f"<td>{html.escape(str(group.get('temporary_member_count') or 0))}</td>"
            f"<td>{html.escape(str(group.get('permission_count') or 0))}</td>"
            f"<td>{html.escape(str(group.get('prefix') or '-'))}</td>"
            f"<td>{html.escape(str(group.get('suffix') or '-'))}</td></tr>"
        )
    profile_rows = []
    group_options = "".join(f"<option value='{html.escape(str(group.get('name')))}'>{html.escape(str(group.get('name')))}</option>" for group in overview.get("groups") or [])
    group_datalist = f"<datalist id='group-list'>{group_options}</datalist>"
    profile_options = "".join(f"<option value='{html.escape(str(profile.get('profile_id')))}'>{html.escape(str(profile.get('display_name') or profile.get('profile_id')))}</option>" for profile in profiles)
    for profile in overview.get("profiles") or []:
        assigned = profile.get("groups") or {}
        effective = profile.get("effective_permissions") or []
        critical = sum(1 for item in effective if item.get("critical"))
        conflicts = sum(1 for item in effective if item.get("effective") == "conflict")
        profile_rows.append(
            f"<tr><td>{html.escape(str(profile.get('display_name') or profile.get('profile_id')))}<div><code>{html.escape(str(profile.get('profile_id')))}</code></div></td>"
            f"<td>{html.escape(', '.join(assigned.keys()) or '-')}</td><td>{html.escape(str(profile.get('sync_status') or 'none'))}</td>"
            f"<td>{len(effective)}</td><td>{conflicts}</td><td>{critical}</td></tr>"
        )
    command_rows = []
    for command in overview.get("commands") or []:
        permission = str(command.get("permission") or "")
        assign_form = "-"
        if is_admin and permission:
            assign_form = (
                f"<form method='post' action='./permissions_action?action=assign_command_permission' class='inline-controls'>"
                f"<input type='hidden' name='permission' value='{html.escape(permission)}'>"
                f"<input name='groups' list='group-list' placeholder='default, builder'>"
                f"<button type='submit'>Parken</button></form>"
            )
        command_rows.append(
            f"<tr><td><code>{html.escape(str(command.get('command')))}</code></td><td>{html.escape(str(command.get('plugin') or '-'))}</td>"
            f"<td>{html.escape(permission or '-')}</td><td>{html.escape(str(command.get('detection') or 'unknown'))}</td>"
            f"<td>{html.escape(', '.join(command.get('aliases') or []) or '-')}</td><td>{html.escape(str(command.get('description') or '-'))}</td><td>{assign_form}</td></tr>"
        )
    audit_rows = []
    for entry in overview.get("audit") or []:
        audit_rows.append(
            f"<tr><td>{html.escape(str(entry.get('timestamp') or ''))}</td><td>{html.escape(str(entry.get('actor') or ''))}</td>"
            f"<td>{html.escape(str(entry.get('action') or ''))}</td><td>{html.escape(str(entry.get('target') or entry.get('profile_id') or ''))}</td>"
            f"<td>{html.escape(str(entry.get('result') or ''))}</td></tr>"
        )
    admin_forms = ""
    if is_admin:
        admin_forms = f"""
  <div class="panel">
    <h2>Gruppenpflege</h2>
    <form method="post" action="./permissions_action?action=create_group" class="inline-controls">
      <input name="group" placeholder="builder">
      <button type="submit">Gruppe erstellen</button>
    </form>
    <form method="post" action="./permissions_action?action=ensure_challenge_groups" class="inline-controls">
      <button class="warning" type="submit">Challenge-Gruppen sicherstellen</button>
    </form>
  </div>
  <div class="panel">
    <h2>Profilgruppe synchronisieren</h2>
    <form method="post" action="./permissions_action?action=add_profile_group" class="config-form">
      <div class="form-grid">
        <label><span>Profil</span><select name="profile_id">{profile_options}</select></label>
        <label><span>Gruppe</span><select name="group">{group_options}</select></label>
        <label><span>Dauer optional</span><input name="duration" placeholder="7d"></label>
      </div>
      <button type="submit">Profil hinzufuegen</button>
    </form>
    <form method="post" action="./permissions_action?action=remove_profile_group" class="config-form">
      <div class="form-grid">
        <label><span>Profil</span><select name="profile_id">{profile_options}</select></label>
        <label><span>Gruppe</span><select name="group">{group_options}</select></label>
      </div>
      <button class="warning" type="submit">Profil entfernen</button>
    </form>
  </div>
  <div class="panel">
    <h2>Gruppen-Permission setzen</h2>
    <form method="post" action="./permissions_action?action=set_group_permission" class="config-form">
      <div class="form-grid">
        <label><span>Gruppe</span><select name="group">{group_options}</select></label>
        <label><span>Permission</span><input name="permission" placeholder="essentials.fly"></label>
        <label><span>Wert</span><select name="value"><option value="true">true</option><option value="false">false</option></select></label>
      </div>
      <div class="checks"><label class="check"><input type="checkbox" name="allow_critical" value="true"><span>Kritische Permission bewusst erlauben</span></label></div>
      <button type="submit">Permission setzen</button>
    </form>
  </div>"""
    return f"""
  <h1>Spieler & Rechte</h1>
  {group_datalist}
  {storage_hint}
  <div class="panel">
    <h2>Spielerprofile</h2>
    <table><thead><tr><th>Profil</th><th>Profilgruppen</th><th>Sync</th><th>Effektive Nodes</th><th>Konflikte</th><th>Kritisch</th></tr></thead><tbody>{''.join(profile_rows) or "<tr><td colspan='6' class='empty'>Keine Profile.</td></tr>"}</tbody></table>
  </div>
  <div class="panel">
    <h2>Gruppen</h2>
    <table><thead><tr><th>Gruppe</th><th>Name</th><th>Gewicht</th><th>Eltern</th><th>Mitglieder</th><th>Temporaer</th><th>Permissions</th><th>Prefix</th><th>Suffix</th></tr></thead><tbody>{''.join(group_rows) or "<tr><td colspan='9' class='empty'>Keine Gruppen aus LuckPerms gelesen.</td></tr>"}</tbody></table>
  </div>
  {admin_forms}
  <div class="panel">
    <h2>Commands</h2>
    <table><thead><tr><th>Command</th><th>Plugin</th><th>Permission</th><th>Erkennung</th><th>Aliase</th><th>Beschreibung</th><th>Gruppen</th></tr></thead><tbody>{''.join(command_rows) or "<tr><td colspan='7' class='empty'>Keine Commands erkannt.</td></tr>"}</tbody></table>
  </div>
  <div class="panel">
    <h2>Audit</h2>
    <table><thead><tr><th>Zeit</th><th>Actor</th><th>Aktion</th><th>Ziel</th><th>Resultat</th></tr></thead><tbody>{''.join(audit_rows) or "<tr><td colspan='5' class='empty'>Noch keine Audit-Eintraege.</td></tr>"}</tbody></table>
  </div>"""


def base_style():
    return """
  <style>
    :root { color-scheme: dark; font-family: system-ui, sans-serif; background: #111; color: #f5f5f5; }
    body { margin: 0; padding: 20px; }
    h1 { margin: 0 0 16px; font-size: 26px; }
    h2 { margin: 0 0 14px; font-size: 22px; }
    .panel { background: #1b1b1b; border: 1px solid #333; border-radius: 8px; padding: 16px; margin-bottom: 16px; }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; border-bottom: 1px solid #333; padding: 10px 8px; vertical-align: top; }
    th { color: #9cc9ef; font-weight: 700; }
    button, .button { background: #1f6fa8; color: white; border: 0; border-radius: 6px; padding: 8px 12px; text-decoration: none; cursor: pointer; margin-right: 8px; }
    textarea { width: 100%; box-sizing: border-box; background: #101010; color: #f5f5f5; border: 1px solid #555; border-radius: 6px; padding: 10px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
    label { display: flex; flex-direction: column; gap: 6px; color: #9cc9ef; font-size: 13px; font-weight: 700; }
    .message, .good { color: #9ee493; }
    .pending, .hint { color: #ffd080; }
    .warning { color: #ff9c9c; }
    .muted, .empty { color: #aaa; }
    code { background: #090909; padding: 2px 5px; border-radius: 4px; }
  </style>"""


def status_players(status):
    players = status.get("players") or []
    if isinstance(players, list):
        return [player for player in players if isinstance(player, dict)]
    return []


def render_player_identity(player):
    name = html.escape(str(player.get("display_name") or player.get("name") or player.get("server_name") or ""))
    platform = str(player.get("platform") or "java")
    platform_label = "Bedrock" if platform == "bedrock" else "Java"
    detail = ""
    if platform == "bedrock" and player.get("server_name"):
        detail = f"<div class='muted'>Servername: <code>{html.escape(str(player.get('server_name')))}</code></div>"
    return name, platform_label, detail


def render_player_admin_panel(options, status):
    if not status.get("online"):
        state = str(status.get("control_state") or "")
        message = "Server startet gerade. Spieler-Verwaltung wird aktiv, sobald Minecraft online ist." if state == "starting" else "Minecraft ist offline. Spieler-Verwaltung ist erst bei laufendem Server verfuegbar."
        return f"""
  <div class="panel">
    <h2>Spieler verwalten</h2>
    <p class="hint">{message}</p>
  </div>"""
    if not rcon_available(options):
        return """
  <div class="panel">
    <h2>Spieler verwalten</h2>
    <p class="hint">Kick/Ban braucht RCON. Aktiviere im Adminmodus `enable_rcon` und setze ein `rcon_password`, dann Server neu starten.</p>
  </div>"""
    players = status_players(status)
    if not players:
        players = [{"display_name": name, "server_name": name, "platform": "java"} for name in online_players(options)]
    bans = banned_players()
    ops = op_players()
    player_cards = []
    for player in players:
        server_name = safe_player_name(player.get("server_name") or player.get("name") or player.get("display_name"))
        if not server_name:
            continue
        escaped, platform_label, detail = render_player_identity(player)
        quoted = quote(server_name)
        is_op = server_name.lower() in ops
        op_badge = "<span class='badge warning'>OP</span>" if is_op else "<span class='badge muted'>Spieler</span>"
        platform_badge = f"<span class='badge muted'>{platform_label}</span>"
        mode_options = "".join(f"<option value='{mode}'>{mode}</option>" for mode in ("survival", "creative", "adventure", "spectator"))
        quick_give_buttons = "".join(
            "<form method='post' action='./player_action?action=give_quick&player={player}'>"
            "<input type='hidden' name='return_tab' value='admin'>"
            "<input type='hidden' name='item' value='{item}'>"
            "<input type='hidden' name='amount' value='{amount}'>"
            "<button class='warning' type='submit' title='{item}'>{label}</button>"
            "</form>".format(
                player=quoted,
                item=html.escape(item),
                amount=amount,
                label=html.escape(label),
            )
            for label, item, amount in QUICK_GIVE_ITEMS
        )
        player_cards.append(
            f"""
      <div class="player-card">
        <div class="player-head">
          <div>
            <h3>{escaped}</h3>
            <div class="muted">Online-Spieler</div>
            {detail}
          </div>
          <div class="badges"><span class="badge good">ONLINE</span>{platform_badge}{op_badge}</div>
        </div>
        <div class="action-section">
          <div class="section-title">Moderation</div>
          <form method="post" action="./player_action?action=kick&player={quoted}"><input type="hidden" name="return_tab" value="admin"><button type="submit">Kick</button></form>
          <form method="post" action="./player_action?action=ban&player={quoted}" onsubmit="return confirm('Spieler wirklich bannen?')"><input type="hidden" name="return_tab" value="admin"><button class="danger" type="submit">Ban</button></form>
        </div>
        <div class="action-section">
          <div class="section-title">Rechte</div>
          <form method="post" action="./player_action?action=op&player={quoted}" onsubmit="return confirm('OP-Rechte wirklich vergeben?')"><input type="hidden" name="return_tab" value="admin"><button class="warning" type="submit">OP geben</button></form>
          <form method="post" action="./player_action?action=deop&player={quoted}" onsubmit="return confirm('OP-Rechte wirklich entfernen?')"><input type="hidden" name="return_tab" value="admin"><button class="warning" type="submit">OP entfernen</button></form>
        </div>
        <div class="action-section">
          <div class="section-title">Gameplay</div>
          <form class="inline-controls" method="post" action="./player_action?action=gamemode&player={quoted}">
            <input type="hidden" name="return_tab" value="admin">
            <select name="gamemode">{mode_options}</select>
            <button type="submit">Setzen</button>
          </form>
        </div>
        <div class="action-section">
          <div class="section-title">Quick Give</div>
          <div class="button-row">{quick_give_buttons}</div>
          <form class="inline-controls give-form" method="post" action="./player_action?action=give&player={quoted}" onsubmit="return confirm('Item wirklich geben?')">
            <input type="hidden" name="return_tab" value="admin">
            <input name="item" value="minecraft:diamond" placeholder="minecraft:diamond">
            <input class="small-input" name="amount" type="number" min="1" max="2304" value="64">
            <button class="warning" type="submit">Geben</button>
          </form>
        </div>
      </div>"""
        )
    banned_rows = []
    for player in bans:
        escaped = html.escape(player)
        quoted = quote(player)
        banned_rows.append(
            f"<tr><td>{escaped}</td><td>"
            f"<form method='post' action='./player_action?action=unban&player={quoted}'><input type='hidden' name='return_tab' value='admin'><button type='submit'>Unban</button></form>"
            "</td></tr>"
        )
    player_grid = "\n".join(player_cards) or "<div class='empty'>Keine Spieler online.</div>"
    banned_table = "\n".join(banned_rows) or "<tr><td colspan='2' class='empty'>Keine Spieler gebannt.</td></tr>"
    return f"""
  <h1>Spieler</h1>
  <div class="panel">
    <div class="grid">
      <div class="metric"><div class="label">Online</div><div class="value">{html.escape(str(status.get('players_online', 0)))} / {html.escape(str(status.get('players_max', 0)))}</div></div>
      <div class="metric"><div class="label">Java</div><div class="value">{html.escape(str(status.get('players_java', 0)))}</div></div>
      <div class="metric"><div class="label">Bedrock</div><div class="value">{html.escape(str(status.get('players_bedrock', 0)))}</div></div>
      <div class="metric"><div class="label">RCON</div><div class="value good">Aktiv</div></div>
      <div class="metric"><div class="label">Adminmodus</div><div class="value good">Aktiv</div></div>
    </div>
    <div style="margin-top: 14px;">
      <form method="post" action="./player_action?action=broadcast" class="inline-controls">
        <input type="hidden" name="return_tab" value="admin">
        <input name="message" placeholder="Nachricht an alle Spieler">
        <button type="submit">Broadcast senden</button>
      </form>
    </div>
  </div>
  <div class="player-grid">
    {player_grid}
  </div>
  <div class="panel">
    <h2>Banliste</h2>
    <table>
      <thead><tr><th>Spieler</th><th>Aktionen</th></tr></thead>
      <tbody>{banned_table}</tbody>
    </table>
  </div>"""


def render_player_user_panel(options, status):
    if not status.get("online"):
        state = str(status.get("control_state") or "")
        message = "Server startet gerade. Spieleranzeige wird aktiv, sobald Minecraft online ist." if state == "starting" else "Minecraft ist offline. Spieleranzeige ist erst bei laufendem Server verfuegbar."
        return f"""
  <div class="panel">
    <h2>Spieler</h2>
    <p class="hint">{message}</p>
  </div>"""
    if not rcon_available(options):
        return """
  <div class="panel">
    <h2>Spieler</h2>
    <p class="hint">Kick/Ban braucht RCON. Bitte einen Admin, RCON zu aktivieren.</p>
  </div>"""

    players = status_players(status)
    if not players:
        players = [{"display_name": name, "server_name": name, "platform": "java"} for name in online_players(options)]
    bans = banned_players()
    player_rows = []
    for player in players:
        server_name = safe_player_name(player.get("server_name") or player.get("name") or player.get("display_name"))
        if not server_name:
            continue
        escaped, platform_label, detail = render_player_identity(player)
        quoted = quote(server_name)
        player_rows.append(
            f"<tr><td>{escaped}<div class='muted'>Plattform: {platform_label}</div>{detail}</td><td>"
            f"<form method='post' action='./player_action?action=kick&player={quoted}'><button type='submit'>Kick</button></form>"
            f"<form method='post' action='./player_action?action=ban&player={quoted}' onsubmit=\"return confirm('Spieler wirklich bannen?')\"><button class='danger' type='submit'>Ban</button></form>"
            "</td></tr>"
        )
    banned_rows = []
    for player in bans:
        escaped = html.escape(player)
        quoted = quote(player)
        banned_rows.append(
            f"<tr><td>{escaped}</td><td>"
            f"<form method='post' action='./player_action?action=unban&player={quoted}'><button type='submit'>Unban</button></form>"
            "</td></tr>"
        )
    player_table = "\n".join(player_rows) or "<tr><td colspan='2' class='empty'>Keine Spieler online.</td></tr>"
    banned_table = "\n".join(banned_rows) or "<tr><td colspan='2' class='empty'>Keine Spieler gebannt.</td></tr>"
    return f"""
  <h1>Spieler</h1>
  <div class="panel">
    <h2>Online</h2>
    <table>
      <thead><tr><th>Spieler</th><th>Aktionen</th></tr></thead>
      <tbody>{player_table}</tbody>
    </table>
  </div>
  <div class="panel">
    <h2>Banliste</h2>
    <table>
      <thead><tr><th>Spieler</th><th>Aktionen</th></tr></thead>
      <tbody>{banned_table}</tbody>
    </table>
  </div>"""


class PluginBrowser(BaseHTTPRequestHandler):
    server_version = "ha-minecraft-plugin-browser/1.0"

    def send_no_cache_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")

    def send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_no_cache_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, page, status=HTTPStatus.OK):
        body = page.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_no_cache_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self, limit=1024 * 1024):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        if length > limit:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return None
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return None
        return payload if isinstance(payload, dict) else {}

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/plugin-pins":
            pins = load_plugin_pins_module()
            self.send_json({"plugins": pins.status_rows(DATA_DIR), "settings": pins.load_settings(DATA_DIR),
                            "checked_at": pins.load_check(DATA_DIR)["checked_at"],
                            "active": plugin_pins_active(load_options())})
            return
        if parsed.path in {"", "/", "/index.html"}:
            params = parse_qs(parsed.query)
            self.render_index(
                folder=params.get("folder", ["plugins"])[0],
                tab=params.get("tab", ["dashboard"])[0],
                selected_player=params.get("player", [""])[0],
                selected_combination=params.get("combo", [""])[0],
                edit_challenge=params.get("edit_challenge", [""])[0],
                sort_key=params.get("sort", ["name"])[0],
                direction=params.get("dir", ["asc"])[0],
            )
            return
        if parsed.path == "/api/security/status":
            options = load_options()
            security = load_security_module()
            self.send_json({"security": security.get_security_status(options, security.data_paths(DATA_DIR))})
            return
        if parsed.path in {"/api/security/anti-xray", "/api/security/grim"}:
            options = load_options()
            security = load_security_module()
            payload = security.get_security_status(options, security.data_paths(DATA_DIR))
            key = "anti_xray" if parsed.path.endswith("anti-xray") else "grim"
            self.send_json({key: payload.get(key, {})})
            return
        if parsed.path == "/api/security/punishments":
            security = load_security_module()
            self.send_json(security.load_punishments(security.data_paths(DATA_DIR)))
            return
        if parsed.path == "/api/security/events":
            params = parse_qs(parsed.query)
            limit = safe_amount(params.get("limit", ["100"])[0], default=100, maximum=5000)
            security = load_security_module()
            self.send_json({"events": security.get_security_events(security.data_paths(DATA_DIR), limit)})
            return
        if parsed.path == "/api/security/xray":
            options = load_options()
            security = load_security_module()
            self.send_json({"xray_suspicion": security.xray_suspicion_status(options, security.data_paths(DATA_DIR))})
            return
        if parsed.path == "/api/security/autokick":
            options = load_options()
            security = load_security_module()
            self.send_json({"autokick": security.autokick_status(options, security.data_paths(DATA_DIR))})
            return
        if parsed.path == "/security/punishments":
            self.send_html(render_security_punishments_page(is_admin=self.is_admin(load_options())))
            return
        if parsed.path == "/security/events":
            self.send_html(render_security_events_page())
            return
        if parsed.path == "/download":
            params = parse_qs(parsed.query)
            self.download(params.get("folder", ["plugins"])[0], params.get("name", [""])[0])
            return
        if parsed.path == "/playit_action":
            params = parse_qs(parsed.query)
            self.playit_action(params.get("action", [""])[0])
            return
        if parsed.path == "/command":
            self.redirect_home()
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        if parsed.path in {"", "/", "/index.html"} and params.get("security_action"):
            self.handle_security_page_action(params.get("security_action", [""])[0])
            return
        if parsed.path == "/api/security/reconcile":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            security = load_security_module()
            self.send_json({"security": security.prepare_security(options, security.data_paths(DATA_DIR))})
            return
        if parsed.path in {"/api/security/grim/install", "/api/security/grim/update", "/api/security/grim/enable", "/api/security/grim/disable", "/api/security/grim/test-beta"}:
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            if parsed.path.endswith("/disable"):
                options["grim_enabled"] = False
                write_options(options)
            elif parsed.path.endswith("/enable"):
                options["grim_enabled"] = True
                write_options(options)
            elif parsed.path.endswith("/test-beta"):
                options["grim_enabled"] = True
                options["grim_update_channel"] = "beta"
                write_options(options)
            security = load_security_module()
            options["_grim_install_requested"] = parsed.path.endswith(("/install", "/update"))
            options["_grim_explicit_enable"] = parsed.path.endswith("/enable")
            payload = security.prepare_security(options, security.data_paths(DATA_DIR))
            self.send_json({"grim": payload.get("grim", {}), "security": payload})
            return
        if parsed.path == "/api/security/viaversion/fix":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            security = load_security_module()
            try:
                self.send_json({"via_version": security.fix_viaversion_placement_rotation(security.data_paths(DATA_DIR))})
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/security/anti-xray":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            body = self.read_json_body()
            if body is None:
                return
            for key in ("anti_xray_enabled", "anti_xray_engine_mode", "anti_xray_manage_defaults", "anti_xray_manage_nether", "anti_xray_manage_end"):
                if key in body:
                    options[key] = body[key]
            write_options(options)
            security = load_security_module()
            payload = security.prepare_security(options, security.data_paths(DATA_DIR))
            self.send_json({"anti_xray": payload.get("anti_xray", {})})
            return
        if parsed.path in {"/api/security/punishments/validate", "/api/security/punishments"}:
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            body = self.read_json_body()
            if body is None:
                return
            raw = str(body.get("yaml") or body.get("raw") or "")
            security = load_security_module()
            paths = security.data_paths(DATA_DIR)
            try:
                data = security.yaml.safe_load(raw) if security.yaml else None
                validation = security.validate_punishments_document(data)
                if parsed.path.endswith("/validate"):
                    self.send_json(validation)
                else:
                    payload = security.save_punishments(paths, raw, body.get("expected_sha") or None, bool(body.get("force")))
                    self.send_json(payload)
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/security/events/clear":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            body = self.read_json_body()
            if body is None:
                return
            if body.get("confirm") != "clear":
                self.send_json({"error": "confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            security = load_security_module()
            security.atomic_write_text(security.data_paths(DATA_DIR)["events"], "")
            self.send_json({"events": []})
            return
        if parsed.path == "/api/security/xray/observation":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            body = self.read_json_body()
            if body is None:
                return
            security = load_security_module()
            result = security.record_xray_observation(security.data_paths(DATA_DIR), options, body)
            self.send_json(result, HTTPStatus.OK if result.get("recorded") else HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/security/xray/import-current":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            security = load_security_module()
            self.send_json(security.import_current_xray_stats(security.data_paths(DATA_DIR), options))
            return
        if parsed.path == "/api/security/xray/rules":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            body = self.read_json_body()
            if body is None:
                return
            security = load_security_module()
            self.send_json({"rules": security.save_xray_rules(security.data_paths(DATA_DIR), body, options)})
            return
        if parsed.path == "/api/security/xray/reset":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            security = load_security_module()
            self.send_json(security.reset_xray_suspicion(security.data_paths(DATA_DIR)))
            return
        if parsed.path in {"/api/security/autokick/global", "/api/security/autokick/rule", "/api/security/autokick/reset-stats", "/api/security/autokick/reset-rule", "/api/security/autokick/delete", "/api/security/autokick/disable-all"}:
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            body = self.read_json_body()
            if body is None:
                return
            security = load_security_module()
            paths = security.data_paths(DATA_DIR)
            try:
                if parsed.path.endswith("/global"):
                    payload = security.update_autokick_global(paths, body)
                elif parsed.path.endswith("/rule"):
                    payload = security.update_autokick_rule(paths, body.get("key", ""), body)
                elif parsed.path.endswith("/reset-stats"):
                    payload = security.reset_combination_stats(paths, body.get("key") or None)
                elif parsed.path.endswith("/reset-rule"):
                    payload = security.reset_autokick_rule(paths, body.get("key", ""))
                elif parsed.path.endswith("/delete"):
                    payload = security.delete_combination(paths, body.get("key", ""))
                else:
                    payload = security.disable_all_autokick_rules(paths)
                self.send_json({"autokick": payload})
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/security/punishments/save":
            options = load_options()
            if not self.is_admin(options):
                self.send_html(render_security_punishments_page("Speichern ist nur im Adminmodus verfuegbar.", False), HTTPStatus.FORBIDDEN)
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            try:
                security.save_punishments(security.data_paths(DATA_DIR), str(form.get("yaml") or ""), form.get("expected_sha") or None, False)
                self.send_html(render_security_punishments_page("punishments.yml gespeichert.", True))
            except Exception as exc:
                self.send_html(render_security_punishments_page(f"Speichern fehlgeschlagen: {exc}", True), HTTPStatus.BAD_REQUEST)
            return
        if parsed.path.startswith("/security/"):
            self.handle_security_page_action(parsed.path.rsplit("/", 1)[-1])
            return
        if parsed.path == "/command":
            params = parse_qs(parsed.query)
            form = parse_urlencoded_form(self)
            if form is None:
                return
            self.handle_command(params.get("action", [""])[0], form.get("slot", ""))
            return
        if parsed.path == "/upload":
            self.upload(parse_qs(parsed.query).get("folder", ["plugins"])[0])
            return
        if parsed.path == "/delete":
            params = parse_qs(parsed.query)
            self.delete(params.get("folder", ["plugins"])[0], params.get("name", [""])[0])
            return
        if parsed.path == "/jar_action":
            params = parse_qs(parsed.query)
            self.jar_action(params.get("action", [""])[0], params.get("name", [""])[0])
            return
        if parsed.path == "/save_config":
            self.save_config()
            return
        if parsed.path == "/backup_action":
            params = parse_qs(parsed.query)
            self.backup_action(params.get("action", [""])[0], params.get("backup", [""])[0])
            return
        if parsed.path == "/world_action":
            params = parse_qs(parsed.query)
            self.world_action(params.get("action", [""])[0], params.get("world", [""])[0])
            return
        if parsed.path == "/autorefresh_action":
            self.autorefresh_action()
            return
        if parsed.path == "/bedrock_action":
            params = parse_qs(parsed.query)
            self.bedrock_action(params.get("action", [""])[0])
            return
        if parsed.path == "/admin_login":
            self.admin_login()
            return
        if parsed.path == "/admin_logout":
            self.admin_logout()
            return
        if parsed.path == "/set_admin_password":
            self.set_admin_password()
            return
        if parsed.path == "/player_action":
            params = parse_qs(parsed.query)
            self.player_action(params.get("action", [""])[0], params.get("player", [""])[0])
            return
        if parsed.path == "/challenge_action":
            params = parse_qs(parsed.query)
            self.challenge_action(params.get("action", [""])[0])
            return
        if parsed.path == "/permissions_action":
            params = parse_qs(parsed.query)
            self.permissions_action(params.get("action", [""])[0])
            return
        if parsed.path == "/playit_action":
            params = parse_qs(parsed.query)
            self.playit_action(params.get("action", [""])[0])
            return
        if parsed.path == "/plugin_pins_action":
            params = parse_qs(parsed.query)
            self.plugin_pins_action(params.get("action", [""])[0])
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def handle_security_page_action(self, action):
        options = load_options()
        if action == "reconcile":
            if not self.require_jar_admin(options):
                return
            security = load_security_module()
            security.prepare_security(options, security.data_paths(DATA_DIR))
            self.render_index("Security-Konfiguration wurde geprueft. Aenderungen wirken beim naechsten Neustart.", tab="admin")
            return
        if action == "grim_beta":
            if not self.require_jar_admin(options):
                return
            options["grim_enabled"] = True
            options["grim_update_channel"] = "beta"
            write_options(options)
            security = load_security_module()
            security.prepare_security(options, security.data_paths(DATA_DIR))
            self.render_index("Grim Update-Kanal auf Vorabversion gestellt. Starte den Server neu, um die neue JAR zu testen.", tab="admin")
            return
        if action == "fix_viaversion":
            if not self.is_admin(options):
                self.render_index("ViaVersion kann nur im Adminmodus korrigiert werden.", tab="admin")
                return
            security = load_security_module()
            try:
                security.fix_viaversion_placement_rotation(security.data_paths(DATA_DIR))
                self.render_index("ViaVersion fix-1_21-placement-rotation wurde deaktiviert. Bitte Minecraft neu starten.", tab="admin")
            except Exception as exc:
                self.render_index(f"ViaVersion konnte nicht korrigiert werden: {exc}", tab="admin")
            return
        if action == "xray_import":
            if not self.is_admin(options):
                self.render_index("Xray-Stats importieren ist nur im Adminmodus verfuegbar.", tab="admin")
                return
            security = load_security_module()
            result = security.import_current_xray_stats(security.data_paths(DATA_DIR), options)
            self.render_index(f"Xray-Stats importiert: {result.get('imported', 0)} Beobachtungen.", tab="admin")
            return
        if action == "xray_reset":
            if not self.is_admin(options):
                self.render_index("Xray-Score zuruecksetzen ist nur im Adminmodus verfuegbar.", tab="admin")
                return
            security = load_security_module()
            security.reset_xray_suspicion(security.data_paths(DATA_DIR))
            self.render_index("Xray-Score wurde zurueckgesetzt. Beim naechsten Scan wird eine neue Baseline angelegt.", tab="admin")
            return
        if action == "xray_reset_player":
            if not self.is_admin(options):
                self.render_index("Xray-Score zuruecksetzen ist nur im Adminmodus verfuegbar.")
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            try:
                result = security.reset_xray_player(security.data_paths(DATA_DIR), form.get("player", ""))
                self.render_index(f"Xray-Score fuer {result.get('player')} wurde zurueckgesetzt.", tab="players", selected_player=result.get("player", ""))
            except Exception as exc:
                self.render_index(f"Xray-Score konnte nicht zurueckgesetzt werden: {exc}", tab="players")
            return
        if action == "max_score_reset_player":
            if not self.is_admin(options):
                self.render_index("Max-Score zuruecksetzen ist nur im Adminmodus verfuegbar.")
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            try:
                result = security.reset_player_max_score(security.data_paths(DATA_DIR), form.get("player", ""))
                self.render_index(f"Max-Score fuer {result.get('player')} wurde zurueckgesetzt.", tab="players", selected_player=result.get("player", ""))
            except Exception as exc:
                self.render_index(f"Max-Score konnte nicht zurueckgesetzt werden: {exc}", tab="players")
            return
        if action == "grim_reset_player":
            if not self.is_admin(options):
                self.render_index("Grim-Score zuruecksetzen ist nur im Adminmodus verfuegbar.")
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            try:
                result = security.reset_grim_player(security.data_paths(DATA_DIR), form.get("player", ""), form.get("target", "both"))
                self.render_index(f"Grim-Score fuer {result.get('player')} wurde zurueckgesetzt.", tab="players", selected_player=result.get("player", ""))
            except Exception as exc:
                self.render_index(f"Grim-Score konnte nicht zurueckgesetzt werden: {exc}", tab="players")
            return
        if action == "security_reset_player":
            if not self.is_admin(options):
                self.render_index("Security-Score zuruecksetzen ist nur im Adminmodus verfuegbar.")
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            try:
                result = security.reset_security_player(security.data_paths(DATA_DIR), form.get("player", ""), form.get("target", "both"))
                self.render_index(f"Security-Scores fuer {result.get('player')} wurden zurueckgesetzt.", tab="players", selected_player=result.get("player", ""))
            except Exception as exc:
                self.render_index(f"Security-Score konnte nicht zurueckgesetzt werden: {exc}", tab="players")
            return
        if action == "autokick_global":
            if not self.is_admin(options):
                self.render_index("Kickconfig ist nur im Adminmodus verfuegbar.", tab="kickconfig")
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            payload = {
                "enabled": str(form.get("enabled") or "false").lower() == "true",
                "combination_window_seconds": form.get("combination_window_seconds"),
                "combination_settle_seconds": form.get("combination_settle_seconds"),
                "default_cooldown_seconds": form.get("default_cooldown_seconds"),
            }
            security.update_autokick_global(security.data_paths(DATA_DIR), payload)
            self.render_index("Globale Kickconfig wurde gespeichert.", tab="kickconfig")
            return
        if action == "autokick_rule":
            if not self.is_admin(options):
                self.render_index("Kickconfig ist nur im Adminmodus verfuegbar.", tab="kickconfig")
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            key = form.get("key", "")
            payload = {
                "enabled": str(form.get("enabled") or "false").lower() == "true",
                "autokick": str(form.get("autokick") or "false").lower() == "true",
                "match_mode": form.get("match_mode", "exact"),
                "minimum_confidence": form.get("minimum_confidence", "high"),
                "block_on_false_positive_context": str(form.get("block_on_false_positive_context") or "true").lower() == "true",
                "rcon_alert_target": form.get("rcon_alert_target", "off"),
                "rcon_alert_players": form.get("rcon_alert_players", ""),
                "cooldown_seconds": form.get("cooldown_seconds", "300"),
            }
            security.update_autokick_rule(security.data_paths(DATA_DIR), key, payload)
            self.render_index("Kombinationsregel wurde gespeichert.", tab="kickconfig", selected_combination=security.build_combination_key(key.split("|")))
            return
        if action in {"autokick_reset_stats", "autokick_reset_rule", "autokick_delete", "autokick_disable_all", "autokick_reset_all_stats"}:
            if not self.is_admin(options):
                self.render_index("Kickconfig ist nur im Adminmodus verfuegbar.", tab="kickconfig")
                return
            form = parse_urlencoded_form(self) if action not in {"autokick_disable_all", "autokick_reset_all_stats"} else {}
            if form is None:
                return
            security = load_security_module()
            key = form.get("key", "") if isinstance(form, dict) else ""
            try:
                if action == "autokick_reset_stats":
                    security.reset_combination_stats(security.data_paths(DATA_DIR), key)
                    message = "Kombinationsstatistik wurde zurueckgesetzt."
                elif action == "autokick_reset_rule":
                    security.reset_autokick_rule(security.data_paths(DATA_DIR), key)
                    message = "Kombinationsregel wurde zurueckgesetzt."
                elif action == "autokick_delete":
                    security.delete_combination(security.data_paths(DATA_DIR), key)
                    message = "Kombination wurde geloescht."
                    key = ""
                elif action == "autokick_disable_all":
                    security.disable_all_autokick_rules(security.data_paths(DATA_DIR))
                    message = "Alle Autokick-Regeln wurden deaktiviert."
                else:
                    security.reset_combination_stats(security.data_paths(DATA_DIR))
                    message = "Alle Kombinationsstatistiken wurden zurueckgesetzt."
                self.render_index(message, tab="kickconfig", selected_combination=key)
            except Exception as exc:
                self.render_index(f"Kickconfig-Aktion fehlgeschlagen: {exc}", tab="kickconfig", selected_combination=key)
            return
        if action == "xray_rules":
            if not self.is_admin(options):
                self.render_index("Xray-Regeln speichern ist nur im Adminmodus verfuegbar.", tab="admin")
                return
            form = parse_urlencoded_form(self)
            if form is None:
                return
            security = load_security_module()
            rules = security.load_xray_rules(security.data_paths(DATA_DIR), options)
            payload = {
                "window_minutes": form.get("window_minutes"),
                "alert_threshold": form.get("alert_threshold"),
                "alert_cooldown_seconds": form.get("alert_cooldown_seconds"),
                "blocks": {},
            }
            for block, rule in (rules.get("blocks") or {}).items():
                block_id = str(block).replace("minecraft:", "")
                payload["blocks"][block] = {
                    "enabled": f"xray_enabled_{block_id}" in form,
                    "weight": form.get(f"xray_weight_{block_id}", rule.get("weight", 0)),
                }
            security.save_xray_rules(security.data_paths(DATA_DIR), payload, options)
            self.render_index("Xray-Regeln wurden gespeichert. Bestehende Beobachtungen werden beim naechsten Status-Poll neu bewertet.", tab="admin")
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/security/events":
            options = load_options()
            if not self.is_admin(options):
                self.send_json({"error": "admin required"}, HTTPStatus.FORBIDDEN)
                return
            body = self.read_json_body()
            if body is None:
                return
            if body.get("confirm") != "clear":
                self.send_json({"error": "confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            security = load_security_module()
            security.atomic_write_text(security.data_paths(DATA_DIR)["events"], "")
            self.send_json({"events": []})
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def is_admin(self, options):
        if self.is_ha_admin():
            return True
        if self.admin_user(options):
            return True
        password = admin_password(options)
        cookie = cookie_values(self.headers.get("Cookie")).get(ADMIN_COOKIE_NAME, "")
        return valid_admin_cookie(password, cookie)

    def is_ha_admin(self):
        return any(truthy_header(self.headers.get(name)) for name in HA_ADMIN_HEADERS)

    def admin_user(self, options):
        return matching_admin_user(self.headers, options)

    def require_jar_admin(self, options=None):
        if self.is_admin(load_options() if options is None else options):
            return True
        self.send_json({"error": "JAR-Aenderungen sind nur im Adminmodus erlaubt."}, HTTPStatus.FORBIDDEN)
        return False

    def render_index(self, message="", folder="plugins", cookie_header="", tab="dashboard", selected_player="", selected_combination="", edit_challenge="", sort_key="name", direction="asc"):
        folder = folder_key(folder)
        tab = str(tab or "dashboard").lower()
        if tab in {"plugins", "mods"}:
            folder = tab
        if tab not in {"dashboard", "players", "rights", "challenges", "security", "alerts", "kickconfig", "systemmessages", "backup", "worlds", "plugins", "mods", "admin"}:
            tab = "dashboard"
        root = folder_dir(folder)
        status = status_payload()
        options = load_options()
        is_ha_admin = self.is_ha_admin()
        admin_user = self.admin_user(options)
        detected_users = forwarded_user_summary(self.headers)
        is_admin = self.is_admin(options)
        players_online = int(status.get("players_online") or 0)
        disruptive_disabled = players_online > 0
        control_state = str(status.get("control_state") or "")
        if status.get("online"):
            online_text = "Online"
            online_class = "good"
        elif control_state == "starting":
            online_text = "Start pending"
            online_class = "pending"
        elif control_state == "stopping":
            online_text = "Stop pending"
            online_class = "pending"
        else:
            online_text = "Offline"
            online_class = "muted"
        playit_state = str(status.get("playit_state") or "")
        pending_slot = str(status.get("pending_slot") or "")
        autorefresh_disabled_until = read_autorefresh_disabled_until(control_state)
        autorefresh_paused = autorefresh_disabled_until > int(time.time())
        autorefresh_allowed_tab = tab in {"dashboard", "backup", "worlds"}
        auto_refresh = (
            "<meta http-equiv=\"refresh\" content=\"3\">"
            if autorefresh_allowed_tab and not autorefresh_paused and (pending_slot or (control_state in {"starting", "stopping"} and not status.get("online")) or playit_state in {"starting", "stopping"})
            else ""
        )
        active_slot_value = str(status.get("active_world_id") or status.get("active_slot", "world"))
        active_slot = html.escape(active_slot_value)
        active_world = html.escape(str(status.get("active_world", "unknown")))
        server_name = html.escape(str(status.get("active_server_name", "unknown")))
        server_type = html.escape(str(status.get("server_type") or status.get("configured_version") or "unknown"))
        player_text = f"{players_online} / {status.get('players_max', 0)}"
        if int(status.get("players_bedrock") or 0):
            player_text = f"{players_online} (Java {status.get('players_java', 0)}, Bedrock {status.get('players_bedrock', 0)})"
        disable_attr = " disabled" if disruptive_disabled else ""
        restart_title = " title='Gesperrt, solange Spieler online sind'" if disruptive_disabled else ""
        server_online = bool(status.get("online"))
        server_pending = control_state in {"starting", "stopping"}
        can_start = not server_online and control_state != "starting"
        can_stop = server_online or control_state == "starting"
        can_restart = server_online and not disruptive_disabled
        slot_options = []
        dynamic_worlds = status.get("worlds_dynamic") or []
        for item in dynamic_worlds:
            if item.get("archived") or item.get("status") in {"Missing", "Fehlerhaft"}:
                continue
            world_id = str(item.get("id") or item.get("folder") or "")
            selected = " selected" if world_id == active_slot_value else ""
            label = html.escape(f"{item.get('display_name') or item.get('folder')} - {item.get('folder')}")
            slot_options.append(f"<option value='{html.escape(world_id)}'{selected}>{label}</option>")
        if not slot_options:
            fallback_world = str(status.get("active_world_id") or status.get("active_world") or options.get("active_world") or "world")
            fallback_label = str(status.get("active_world") or fallback_world)
            slot_options.append(f"<option value='{html.escape(fallback_world)}' selected>{html.escape(fallback_label)}</option>")
        start_button = "<button type='submit' formaction='./command?action=start'>Start</button>" if can_start else ""
        switch_button = f"<button type='submit' formaction='./command?action=world'{disable_attr}{restart_title}>Welt wechseln</button>"
        world_control_form = (
            "<form method='post' class='inline-controls control-form'>"
            f"<select name='slot'>{''.join(slot_options)}</select>"
            f"{start_button}"
            f"{switch_button}"
            "</form>"
        )
        pending_slot_hint = (
            f"<div class='hint'>Weltwechsel zu <code>{html.escape(pending_slot)}</code> ist angefordert.</div>"
            if pending_slot
            else ""
        )
        stop_form = (
            '<form method="post" action="./command?action=stop"><button class="danger" type="submit">Stop</button></form>'
            if can_stop
            else ""
        )
        restart_form = (
            f'<form method="post" action="./command?action=restart"><button class="warning" type="submit"{restart_title}>Neustart</button></form>'
            if can_restart
            else ""
        )
        kick_all_form = (
            "<form method='post' action='./player_action?action=kick_all' "
            "onsubmit=\"return confirm('Alle Spieler wirklich kicken?')\">"
            f"<input type='hidden' name='return_tab' value='{html.escape(tab)}'>"
            "<button class='warning' type='submit'>Kick all</button></form>"
            if is_admin
            else ""
        )
        if tab in {"plugins", "mods"}:
            for configured in FOLDERS.values():
                configured.mkdir(parents=True, exist_ok=True)
            rows = []
            for path in sorted(root.glob("*.jar"), key=lambda item: item.name.lower()):
                size_mb = path.stat().st_size / 1024 / 1024
                name = html.escape(path.name)
                url_name = quote(path.name)
                descriptor = jar_plugin_descriptor(path) if folder == "plugins" else {"name": "", "valid": None, "warning": ""}
                internal_name = html.escape(descriptor.get("name") or "-")
                if descriptor.get("valid") is False:
                    jar_status = f"<span class='bad'>{html.escape(descriptor.get('warning') or 'ungueltig')}</span>"
                    disable_form = (
                        f"<form method='post' action='./jar_action?action=disable&name={url_name}' "
                        "onsubmit=\"return confirm('Plugin-JAR deaktivieren und nach plugins-disabled verschieben?')\">"
                        f"<button class='warning' type='submit'>Deaktivieren</button></form>"
                    )
                elif descriptor.get("valid") is True:
                    jar_status = "<span class='good'>OK</span>"
                    disable_form = ""
                else:
                    jar_status = "<span class='muted'>n/a</span>"
                    disable_form = ""
                rows.append(
                    f"<tr><td>{name}</td><td>{internal_name}</td><td>{jar_status}</td><td>{size_mb:.1f} MB</td>"
                    f"<td><a class='button' href='./download?folder={folder}&name={url_name}'>Download</a>"
                    f"{disable_form}"
                    f"<form method='post' action='./delete?folder={folder}&name={url_name}' onsubmit=\"return confirm('Datei wirklich loeschen?')\">"
                    f"<button class='danger' type='submit'>Loeschen</button></form></td></tr>"
                )
            table = "\n".join(rows) or "<tr><td colspan='5' class='empty'>Keine JARs vorhanden.</td></tr>"
            tabs = " ".join(
                f"<a class='tab {'active' if key == folder else ''}' href='./?tab={key}'>{label}</a>"
                for key, label in (("plugins", "Plugins"), ("mods", "Mods"))
            )
        top_tabs = " ".join(
            f"<a class='tab {'active' if key == tab else ''}' href='./?tab={key}'>{label}</a>"
            for key, label in (("dashboard", "Dashboard"), ("players", "Spieler"), ("rights", "Spieler & Rechte"), ("challenges", "Challenges"), ("security", "Security"), ("alerts", "Alerts"), ("kickconfig", "Kickconfig"), ("systemmessages", "Systemmessages"), ("backup", "Backup"), ("worlds", "Welten"), ("plugins", "Plugins"), ("mods", "Mods"), ("admin", "Admin"))
        )
        status_panel = f"""
  <div class="panel">
    <div class="grid">
      <div class="metric"><div class="label">Status</div><div class="value {online_class}">{online_text}</div></div>
      <div class="metric"><div class="label">Spieler</div><div class="value">{html.escape(str(player_text))}</div></div>
      <div class="metric"><div class="label">Welt</div><div class="value">{active_world}</div></div>
      <div class="metric"><div class="label">Welt-ID</div><div class="value">{active_slot}</div></div>
      <div class="metric"><div class="label">Server</div><div class="value">{server_name}</div></div>
      <div class="metric"><div class="label">Typ</div><div class="value">{server_type}</div></div>
    </div>
  </div>"""
        control_panel = f"""
  <div class="panel control-bar">
    {world_control_form}
    {stop_form}
    {restart_form}
    {kick_all_form}
    {pending_slot_hint}
    {f"<div class='hint'>Neustart und Weltwechsel sind gesperrt, solange {players_online} Spieler online sind.</div>" if disruptive_disabled else ""}
  </div>"""
        if tab in {"plugins", "mods"}:
            pins_panel = render_plugin_pins_panel(options, is_admin, restart_form) if tab == "plugins" else ""
            jar_panel = f"""
  <h1>JAR Explorer</h1>
  <div class="tabs">{tabs}</div>
  {pins_panel}
  <div class="panel">
    <div><strong>Ordner:</strong> <code>{html.escape(str(root))}</code></div>
    <form method="post" action="./upload?folder={folder}" enctype="multipart/form-data">
      <input type="file" name="plugin" accept=".jar" required>
      <button type="submit">JAR hochladen</button>
    </form>
  </div>
  <div class="panel">
    <table>
      <thead><tr><th>Datei</th><th>Interner Name</th><th>Status</th><th>Groesse</th><th>Aktionen</th></tr></thead>
      <tbody>{table}</tbody>
    </table>
  </div>"""
        # Render only the selected tab; inactive panels may perform expensive I/O.
        if tab == "dashboard":
            tab_content = f"""
  {render_plugin_pins_banner(options)}
  {status_panel}
  {control_panel}
  {render_security_panel(options, status, False)}
  {render_bedrock_panel(status, options, is_admin)}
        {render_playit_panel(options, status, is_admin) if (is_admin or bool(options.get("playit_enabled")) or str(options.get("playit_public_address") or "").strip()) else ""}
        {render_player_user_panel(options, status)}"""
        elif tab == "players":
            tab_content = render_player_intelligence_panel(status, options, selected_player=selected_player, is_admin=is_admin, sort_key=sort_key, direction=direction)
        elif tab == "rights":
            tab_content = render_permissions_panel(status, options, is_admin=is_admin)
        elif tab == "challenges":
            tab_content = render_challenges_panel(status, options, is_admin=is_admin, edit_challenge_id=edit_challenge)
        elif tab == "security":
            tab_content = render_security_panel(options, status, False, show_moderation=True)
        elif tab == "alerts":
            tab_content = render_security_alerts_panel(status, options, is_admin)
        elif tab == "kickconfig":
            tab_content = render_kickconfig_panel(status, options, is_admin, selected_combination)
        elif tab == "systemmessages":
            tab_content = render_systemmessages_panel(options, status, is_admin)
        elif tab == "backup":
            tab_content = render_backup_panel(options, status, is_admin)
        elif tab == "worlds":
            tab_content = render_worlds_panel(options, status, is_admin)
        elif tab == "admin":
            gate = render_admin_gate(options, is_admin, is_ha_admin, admin_user, detected_users, logout_form="admin-logout")
            if is_admin:
                tab_content = render_config_panel(options, gate)
            else:
                tab_content = gate
        else:
            tab_content = jar_panel
        page = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  {auto_refresh}
  <title>Minecraft JAR Explorer</title>
  <style>
    :root {{ color-scheme: dark; font-family: system-ui, sans-serif; background: #111; color: #f5f5f5; }}
    body {{ margin: 0; padding: 20px; }}
    h1 {{ margin: 0 0 16px; font-size: 26px; }}
    .panel {{ background: #1b1b1b; border: 1px solid #333; border-radius: 8px; padding: 16px; margin-bottom: 16px; }}
    .tabs {{ margin-bottom: 16px; }}
    .tab {{ display: inline-block; background: #2a2a2a; color: white; border-radius: 6px; padding: 8px 12px; margin-right: 8px; text-decoration: none; }}
    .tab.active {{ background: #1f6fa8; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ text-align: left; border-bottom: 1px solid #333; padding: 10px 8px; vertical-align: middle; }}
    th {{ color: #9cc9ef; font-weight: 700; }}
    form {{ display: inline; }}
    h2 {{ margin: 0 0 14px; font-size: 22px; }}
    h3 {{ margin: 0 0 12px; font-size: 18px; color: #9cc9ef; }}
    input[type=file] {{ display: block; margin: 10px 0 14px; }}
    input, select {{ background: #303030; color: white; border: 1px solid #555; border-radius: 6px; padding: 9px; }}
    select {{ margin-right: 8px; }}
    button, .button {{ background: #1f6fa8; color: white; border: 0; border-radius: 6px; padding: 8px 12px; text-decoration: none; cursor: pointer; margin-right: 8px; }}
    button:disabled, select:disabled {{ opacity: .45; cursor: not-allowed; }}
    .danger {{ background: #a83232; }}
    .warning {{ background: #8a5d1d; }}
    .message {{ color: #9ee493; margin-bottom: 12px; }}
    .empty {{ color: #aaa; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; }}
    .form-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }}
    .world-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; }}
    .player-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; margin-bottom: 16px; }}
    .player-card {{ background: #1b1b1b; border: 1px solid #333; border-radius: 8px; padding: 16px; }}
    .world-card {{ background: #1b1b1b; border: 1px solid #333; border-radius: 8px; padding: 16px; margin-bottom: 12px; }}
    .player-head {{ display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; margin-bottom: 14px; }}
    .player-head h3 {{ margin: 0 0 4px; color: #f5f5f5; }}
    .badges {{ display: flex; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }}
    .badge {{ display: inline-block; border: 1px solid #444; border-radius: 999px; padding: 3px 8px; font-size: 12px; font-weight: 800; }}
    .badge.good {{ border-color: #3f7d4c; background: #17351f; }}
    .badge.warning {{ border-color: #8a5d1d; background: #38260d; color: #ffd080; }}
    .badge.muted {{ color: #bbb; background: #252525; }}
    .action-section {{ border-top: 1px solid #333; padding-top: 12px; margin-top: 12px; }}
    .section-title {{ color: #9cc9ef; font-size: 13px; font-weight: 800; margin-bottom: 8px; }}
    .button-row {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .inline-controls {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
    .inline-controls input {{ flex: 1 1 220px; }}
    .inline-controls select {{ margin-right: 0; }}
    .small-input {{ max-width: 90px; }}
    .metric {{ background: #111; border: 1px solid #333; border-radius: 8px; padding: 12px; }}
    .metric .label {{ color: #9cc9ef; font-size: 13px; margin-bottom: 6px; }}
    .metric .value {{ font-size: 20px; font-weight: 700; }}
    .subpanel {{ background: #111; border: 1px solid #333; border-radius: 8px; padding: 12px; }}
    label {{ display: flex; flex-direction: column; gap: 6px; color: #9cc9ef; font-size: 13px; font-weight: 700; }}
    label.check {{ flex-direction: row; align-items: center; color: #f5f5f5; font-size: 14px; font-weight: 600; }}
    label.check input {{ width: 18px; height: 18px; }}
    .checks {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; margin-top: 14px; }}
    .config-form {{ display: block; }}
    .login-form {{ display: grid; grid-template-columns: minmax(180px, 320px) auto; gap: 10px; align-items: end; }}
    .control-bar {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
    .control-form {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }}
    .control-form select {{ min-width: 210px; }}
    .mode-panel p {{ margin-top: 0; }}
    .good {{ color: #9ee493; }}
    .pending {{ color: #ffd080; }}
    .muted {{ color: #aaa; }}
    .hint {{ color: #ffd080; margin-top: 10px; }}
    .bad {{ color: #ff8787; }}
    .ghost {{ background: transparent; border: 1px solid #555; }}
    .pins-banner {{ border-color: #8a5d1d; }}
    .pins-note {{ color: #aaa; font-size: 12px; margin-top: 6px; }}
    .pins-settings {{ display: block; line-height: 2; }}
    details.pins-choose {{ display: inline-block; vertical-align: top; }}
    details.pins-choose summary {{ list-style: none; cursor: pointer; display: inline-block; }}
    code {{ background: #090909; padding: 2px 5px; border-radius: 4px; }}
    .mobile-worlds {{ display: none; }}
    @media (max-width: 760px) {{
      body {{ padding: 12px; }}
      .desktop-worlds {{ display: none; }}
      .mobile-worlds {{ display: block; }}
      .tab {{ margin-bottom: 8px; }}
      .control-form select {{ min-width: 100%; }}
    }}
  </style>
</head>
<body>
  <h1>Minecraft Server</h1>
  <div class="tabs">{top_tabs}</div>
  {f"<div class='message'>{html.escape(message)}</div>" if message else ""}
  {tab_content}
</body>
</html>"""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_no_cache_headers()
        if cookie_header:
            self.send_header("Set-Cookie", cookie_header)
        self.send_header("Content-Length", str(len(page.encode("utf-8"))))
        self.end_headers()
        self.wfile.write(page.encode("utf-8"))

    def redirect_home(self, cookie_header="", tab="dashboard"):
        tab = str(tab or "dashboard").lower()
        if tab not in {"dashboard", "players", "rights", "challenges", "security", "alerts", "kickconfig", "systemmessages", "backup", "worlds", "plugins", "mods", "admin"}:
            tab = "dashboard"
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "./" if tab == "dashboard" else f"./?tab={tab}")
        self.send_no_cache_headers()
        if cookie_header:
            self.send_header("Set-Cookie", cookie_header)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def admin_login(self):
        form = parse_urlencoded_form(self)
        if form is None:
            return
        options = load_options()
        if self.is_admin(options):
            self.redirect_home(tab="admin")
            return
        password = admin_password(options)
        entered = str(form.get("ingress_admin_password") or "")
        if password and hmac.compare_digest(password, entered):
            self.redirect_home(cookie_header=set_cookie_header(make_admin_cookie(password)), tab="admin")
            return
        print(
            f"[plugin-browser] admin login failed; forwarded users: {forwarded_user_summary(self.headers)}; allowlist: {', '.join(sorted(admin_user_allowlist(options))) or 'empty'}",
            flush=True,
        )
        self.render_index("Admin-Passwort stimmt nicht.", tab="admin")

    def admin_logout(self):
        self.redirect_home(cookie_header=set_cookie_header("", max_age=0), tab="admin")

    def set_admin_password(self):
        form = parse_urlencoded_form(self)
        if form is None:
            return
        options = load_options()
        existing = admin_password(options)
        if not self.is_admin(options):
            self.render_index("Admin-Passwort kann nur im Adminmodus geaendert werden.", tab="admin")
            return
        new_password = str(form.get("ingress_admin_password") or "").strip()
        if len(new_password) < 4:
            self.render_index("Admin-Passwort muss mindestens 4 Zeichen haben.", tab="admin")
            return
        options["ingress_admin_password"] = new_password
        write_options(options)
        self.redirect_home(cookie_header=set_cookie_header(make_admin_cookie(new_password)), tab="admin")

    def player_action(self, action, player=""):
        options = load_options()
        is_admin = self.is_admin(options)
        user_actions = {"kick", "ban", "unban"}
        if not is_admin and action not in user_actions:
            self.render_index("Diese Spieler-Aktion ist nur im Adminmodus verfuegbar.")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        return_tab = str(form.get("return_tab") or "dashboard").lower()
        if return_tab not in {"dashboard", "players", "rights", "challenges", "security", "alerts", "kickconfig", "systemmessages", "backup", "worlds", "plugins", "mods", "admin"}:
            return_tab = "dashboard"
        def render_action_result(message):
            self.render_index(message, tab=return_tab)
        try:
            if action == "kick_all":
                players = online_players(options, log_errors=True)
                if not players:
                    render_action_result("Keine Spieler online oder RCON-Liste nicht verfuegbar.")
                    return
                for name in players:
                    rcon_command(options, f"kick {name} Serverwartung")
                render_action_result(f"{len(players)} Spieler wurden gekickt.")
                return
            if action == "broadcast":
                message = safe_broadcast_message(form.get("message", ""))
                if not message:
                    render_action_result("Broadcast-Nachricht ist leer.")
                    return
                rcon_command(options, f"say [Home Assistant] {message}")
                render_action_result("Broadcast wurde gesendet.")
                return

            safe_name = safe_player_name(unquote(player))
            if not safe_name:
                render_action_result("Ungueltiger Spielername.")
                return
            if action == "kick":
                rcon_command(options, f"kick {safe_name} Serverwartung")
                render_action_result(f"{safe_name} wurde gekickt.")
            elif action == "ban":
                rcon_command(options, f"ban {safe_name} Banned by Home Assistant")
                render_action_result(f"{safe_name} wurde gebannt.")
            elif action == "unban":
                rcon_command(options, f"pardon {safe_name}")
                render_action_result(f"{safe_name} wurde entbannt.")
            elif action == "op":
                rcon_command(options, f"op {safe_name}")
                render_action_result(f"{safe_name} hat OP-Rechte bekommen.")
            elif action == "deop":
                rcon_command(options, f"deop {safe_name}")
                render_action_result(f"{safe_name} hat keine OP-Rechte mehr.")
            elif action == "gamemode":
                gamemode = str(form.get("gamemode") or "").strip().lower()
                if gamemode not in VALID_GAMEMODES:
                    render_action_result("Ungueltiger Gamemode.")
                    return
                rcon_command(options, f"gamemode {gamemode} {safe_name}")
                render_action_result(f"{safe_name} ist jetzt im Gamemode {gamemode}.")
            elif action in {"give", "give_quick"}:
                item = safe_item_id(form.get("item", ""))
                amount = safe_amount(form.get("amount", "1"))
                if not item:
                    render_action_result("Ungueltige Item-ID.")
                    return
                rcon_command(options, f"give {safe_name} {item} {amount}")
                render_action_result(f"{safe_name} hat {amount}x {item} bekommen.")
            else:
                render_action_result("Unbekannte Spieler-Aktion.")
        except Exception as exc:
            render_action_result(f"Spieler-Aktion fehlgeschlagen: {exc}")

    def plugin_pins_action(self, action):
        """Schreibende Wege der Plugin-Versionen: nur Admin; Wahl wirkt beim naechsten Serverstart."""
        options = load_options()
        if not self.is_admin(options):
            self.render_index("Plugin-Versionen ändern ist nur im Adminmodus verfügbar.", tab="plugins")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        pins = load_plugin_pins_module()
        plugin = str(form.get("plugin") or "")
        label = pins.META.get(plugin, {}).get("label", plugin)
        try:
            if action == "check":
                result = pins.run_check(DATA_DIR)
                failed = [pins.META[pid]["label"] for pid, record in result["plugins"].items() if not record.get("ok")]
                message = "Prüfung abgeschlossen." if not failed else "Prüfung abgeschlossen, Fehler bei: " + ", ".join(failed)
            elif action == "select":
                entry = pins.choose_version(DATA_DIR, plugin, str(form.get("version") or ""))
                message = f"{label} {entry['version']} gewählt, wird beim nächsten Serverstart installiert."
            elif action == "update":
                entry = pins.update_to_latest(DATA_DIR, plugin)
                message = f"{label} {entry['version']} vorgemerkt, wird beim nächsten Serverstart installiert."
            elif action in {"reset", "install"}:
                if plugin not in pins.META:
                    raise ValueError("unbekanntes Plugin")
                if action == "install":
                    pins.set_override(DATA_DIR, plugin, pins.load_override(DATA_DIR).get(plugin) or pins.builtin_entry(plugin))
                    message = f"{label} wird beim nächsten Serverstart auf dem gewählten Stand installiert."
                else:
                    pins.reset_override(DATA_DIR, plugin)
                    message = f"{label} ist zurück auf dem Add-on-Stand, wirksam beim nächsten Serverstart."
            elif action == "settings":
                values = {key: form[key] for key in ("check_interval", "auto_update") if key in form}
                if "backup_before_update" in form:
                    raw = str(form["backup_before_update"]).strip().lower()
                    if raw not in {"true", "on", "1", "false", "off", "0", ""}:
                        raise ValueError("ungültiger Backup-Wert")
                    values["backup_before_update"] = raw in {"true", "on", "1"}
                elif form.get("settings_form") == "plugin_pins":
                    values["backup_before_update"] = False
                pins.save_settings(DATA_DIR, values)
                message = "Einstellungen gespeichert."
            else:
                message = "Unbekannte Aktion."
        except (ValueError, OSError) as exc:
            message = f"Plugin-Versionen: Aktion fehlgeschlagen ({exc})"
        self.render_index(message, tab="plugins")

    def challenge_action(self, action):
        options = load_options()
        if not self.is_admin(options):
            self.render_index("Challenge-Verwaltung ist nur im Adminmodus verfuegbar.", tab="challenges")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        if action in {"link_accounts", "unlink_account", "update_profile"}:
            challenge = load_challenge_module()
            paths = challenge.data_paths(DATA_DIR)
        try:
            if action == "link_accounts":
                account_keys = [value for key, value in form.items() if key.startswith("account_") and value]
                challenge.link_accounts(paths, account_keys, form.get("display_name", ""))
                self.render_index("Accounts wurden zu einem Spielerprofil verbunden.", tab="players")
                return
            if action == "unlink_account":
                challenge.unlink_account(paths, form.get("account_key", ""))
                self.render_index("Account wurde in ein eigenes Spielerprofil getrennt.", tab="players")
                return
            if action == "update_profile":
                profile = challenge.update_profile(
                    paths,
                    form.get("profile_id", ""),
                    {
                        "display_name": form.get("display_name", ""),
                        "current_title": form.get("current_title", ""),
                        "tags": form.get("tags", ""),
                        "birthday": form.get("birthday", ""),
                        "enabled": form.get("enabled") == "true",
                        "external_progress_enabled": form.get("external_progress_enabled") == "true",
                    },
                )
                title = str(profile.get("current_title") or "").strip()
                if title:
                    for command in challenge.visible_title_commands(paths, profile.get("profile_id"), title):
                        try:
                            rcon_command(options, command)
                        except Exception:
                            pass
                self.render_index("Spielerprofil wurde gespeichert.", tab="players")
                return
            api = load_challenge_api_module()
            paths = api.data_paths(DATA_DIR)
            tz = options.get("timezone") or "Europe/Berlin"
            cid = form.get("challenge_id", "")
            if action == "preview":
                self.send_json(api.preview_form(paths, form, tz_name=tz))
                return
            if action in {"launch", "save_template", "export"}:
                result = api.submit_form(paths, form, action, tz_name=tz)
                if action == "export":
                    body = result.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="challenge.json"')
                    self.send_header("Content-Length", str(len(body)))
                    self.send_no_cache_headers()
                    self.end_headers()
                    self.wfile.write(body)
                    return
                message = "Als Vorlage gespeichert." if action == "save_template" else "Challenge wurde gestartet." if result["status"] == "active" else "Challenge wurde geplant."
            elif action == "start_package":
                local = form.get("start_local", "").strip()
                if local and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", local):
                    raise ValueError("Start: gültige lokale Zeit eingeben.")
                api.start_package(paths, form.get("package_id", ""), start_local=local or None, tz_name=tz)
                message = "Paket wurde geplant." if local else "Paket wurde gestartet."
            elif action == "stop_rotation":
                api.stop_rotation(paths)
                message = "Dauerrotation wurde beendet."
            elif action == "duplicate":
                saved = api.duplicate(paths, cid)
                self.render_index("Challenge wurde dupliziert.", tab="challenges", edit_challenge="saved:" + saved["challenge_id"])
                return
            elif action in {"pause", "resume", "start", "complete", "cancel", "delete"}:
                functions = {"pause": api.pause, "resume": api.resume, "start": api.start, "complete": api.end, "cancel": api.cancel, "delete": api.delete}
                functions[action](paths, cid)
                message = {"pause": "Challenge wurde pausiert.", "resume": "Challenge wird fortgesetzt.", "start": "Challenge wurde gestartet.", "complete": "Challenge wurde abgeschlossen und archiviert.", "cancel": "Challenge wurde beendet.", "delete": "Challenge wurde geloescht."}[action]
            else:
                message = "Unbekannte Challenge-Aktion."
            self.render_index(message, tab="challenges")
        except Exception as exc:
            if action == "preview":
                self.send_json({"valid": False, "errors": [str(exc)], "login_preview": ""}, HTTPStatus.BAD_REQUEST)
            else:
                self.render_index(f"Challenge-Aktion fehlgeschlagen: {exc}", tab="challenges")


    def permissions_action(self, action):
        options = load_options()
        if not self.is_admin(options):
            self.render_index("Rechteverwaltung ist nur im Adminmodus verfuegbar.", tab="rights")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        permissions = load_permissions_module()
        paths = permissions.data_paths(DATA_DIR)
        status = status_payload()
        profiles = challenge_overview(status, options).get("profiles") or []
        profiles_by_id = {str(profile.get("profile_id")): profile for profile in profiles}
        actor = self.admin_user(options) or "ingress"
        try:
            if action == "create_group":
                permissions.create_group(paths, options, rcon_command, form.get("group", ""), actor)
                self.render_index("LuckPerms-Gruppe wurde angelegt oder als Auftrag gesendet.", tab="rights")
                return
            if action == "ensure_challenge_groups":
                permissions.ensure_managed_challenge_groups(paths, options, rcon_command, actor)
                self.render_index("Challenge-Gruppen wurden geprueft/angelegt.", tab="rights")
                return
            if action == "enable_yaml_storage":
                result = permissions.ensure_yaml_storage_config(paths, force=True)
                quiet_result = permissions.ensure_log_notify_disabled(paths)
                permissions.append_audit(
                    paths,
                    {
                        "actor": actor,
                        "action": "enable_yaml_storage",
                        "target": "LuckPerms/config.yml",
                        "result": result.get("status"),
                        "changed": result.get("changed"),
                        "quiet_result": quiet_result,
                    },
                )
                self.render_index(result.get("message", "LuckPerms YAML-Storage wurde vorbereitet.") + " " + quiet_result.get("message", "") + " Bitte Minecraft neu starten.", tab="rights")
                return
            if action == "add_profile_group":
                profile = profiles_by_id.get(str(form.get("profile_id") or ""))
                if not profile:
                    raise ValueError("Profil nicht gefunden.")
                permissions.add_profile_to_group(paths, options, rcon_command, profile, form.get("group", ""), form.get("duration", ""), actor)
                self.render_index("Profilgruppe wurde auf verbundene Accounts synchronisiert.", tab="rights")
                return
            if action == "remove_profile_group":
                profile = profiles_by_id.get(str(form.get("profile_id") or ""))
                if not profile:
                    raise ValueError("Profil nicht gefunden.")
                permissions.remove_profile_from_group(paths, options, rcon_command, profile, form.get("group", ""), actor)
                self.render_index("Profilgruppe wurde entfernt und synchronisiert.", tab="rights")
                return
            if action == "set_group_permission":
                permissions.set_group_permission(
                    paths,
                    options,
                    rcon_command,
                    form.get("group", ""),
                    form.get("permission", ""),
                    str(form.get("value") or "true").lower() == "true",
                    actor,
                    form.get("allow_critical") == "true",
                )
                self.render_index("Gruppen-Permission wurde gesetzt.", tab="rights")
                return
            if action == "assign_command_permission":
                permissions.set_permission_for_groups(
                    paths,
                    options,
                    rcon_command,
                    form.get("groups", ""),
                    form.get("permission", ""),
                    True,
                    actor,
                    form.get("allow_critical") == "true",
                )
                self.render_index("Command-Permission wurde an die Gruppe(n) geparkt.", tab="rights")
                return
            self.render_index("Unbekannte Rechte-Aktion.", tab="rights")
        except Exception as exc:
            self.render_index(f"Rechte-Aktion fehlgeschlagen: {exc}", tab="rights")

    def playit_action(self, action):
        options = load_options()
        is_admin = self.is_admin(options)
        form = parse_urlencoded_form(self)
        if form is None:
            return
        return_tab = str(form.get("return_tab") or "dashboard").lower()
        if return_tab not in {"dashboard", "admin"}:
            return_tab = "dashboard"
        if not is_admin and action != "stop":
            self.render_index("playit.gg Start und Neustart sind nur im Adminmodus verfuegbar.", tab=return_tab)
            return
        if not bool(options.get("playit_enabled")):
            self.render_index("", tab=return_tab)
            return
        if action in {"start", "restart"} and not str(options.get("playit_secret") or ""):
            self.render_index("playit.gg Secret Key fehlt.", tab=return_tab)
            return
        if action == "start":
            write_playit_state("starting")
            enqueue_command("playit_start")
            self.render_index("playit.gg Start wurde angefordert.", tab=return_tab)
        elif action == "stop":
            write_playit_state("stopping")
            enqueue_command("playit_stop")
            self.render_index("playit.gg Stop wurde angefordert.", tab=return_tab)
        elif action == "restart":
            write_playit_state("starting")
            enqueue_command("playit_restart")
            self.render_index("playit.gg Neustart wurde angefordert.", tab=return_tab)
        else:
            self.render_index("Unbekannte playit.gg-Aktion.", tab=return_tab)

    def backup_action(self, action, backup=""):
        options = load_options()
        if not self.is_admin(options):
            self.render_index("Backup-Aktionen sind nur im Adminmodus verfuegbar.", tab="backup")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        try:
            if action == "backup_now":
                world = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(form.get("world") or options.get("active_world") or "world")).strip("-")
                enqueue_command("backup_now", slot=world or "world")
                self.render_index("Backup wurde angefordert. Der Controller erstellt es im Hintergrund.", tab="backup")
                return
            safe_name = safe_backup_name(unquote(backup))
            if not safe_name:
                self.render_index("Ungueltiger Backup-Name.", tab="backup")
                return
            if action == "persist":
                set_backup_persistent(safe_name, True)
                self.render_index(f"{safe_name} ist jetzt persistent und wird von der Rotation ausgenommen.", tab="backup")
            elif action == "unpersist":
                set_backup_persistent(safe_name, False)
                self.render_index(f"Persistent-Flag fuer {safe_name} wurde entfernt.", tab="backup")
            elif action == "delete":
                delete_backup(safe_name)
                self.render_index(f"{safe_name} wurde geloescht.", tab="backup")
            elif action == "restore":
                if form.get("confirm") != "restore":
                    self.render_index("Restore braucht eine Bestaetigung.", tab="backup")
                    return
                write_control_state("stopping")
                enqueue_command("restore_backup", backup=safe_name)
                self.render_index(f"Restore von {safe_name} wurde angefordert. Der Server wird dafuer gestoppt.", tab="backup")
            else:
                self.render_index("Unbekannte Backup-Aktion.", tab="backup")
        except Exception as exc:
            self.render_index(f"Backup-Aktion fehlgeschlagen: {exc}", tab="backup")

    def world_action(self, action, world=""):
        options = load_options()
        if not self.is_admin(options):
            self.render_index("Welt-Aktionen sind nur im Adminmodus verfuegbar.", tab="worlds")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        manager = load_world_manager_module()
        operation_locked = False
        activation_reservation = None
        try:
            if not manager.acquire_operation_lock(DATA_DIR):
                self.render_index("Eine Welt-Aktion laeuft bereits. Bitte kurz warten.", tab="worlds")
                return
            operation_locked = True
            options = load_options()
            if action == "scan":
                result = manager.reconcile_options(options, DATA_DIR)
                health = manager.list_world_health(result["options"], DATA_DIR, include_size=True)
                by_id = {item.get("id"): item for item in health}
                for entry in result["options"].get("worlds") or []:
                    current = by_id.get(entry.get("id")) or {}
                    entry["size_bytes"] = int(current.get("size_bytes") or 0)
                    entry["size_mb"] = float(current.get("size_mb") or 0)
                    entry["last_health_scan"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                write_options(result["options"])
                self.render_index(f"Welten gescannt: {result.get('world_count', 0)} Welt(en) registriert.", tab="worlds")
                return
            if action == "create":
                display_name = str(form.get("display_name") or "").strip()
                folder = str(form.get("folder") or display_name).strip()
                owner = str(form.get("owner") or "").strip()
                activate = "activate" in form
                manager.create_world(options, DATA_DIR, folder, display_name, owner)
                write_options(manager.reconcile_options(options, DATA_DIR)["options"])
                if activate:
                    clear_autorefresh_disabled()
                    write_control_state("starting")
                    write_pending_slot(manager.slugify(folder))
                    activation_reservation = manager.reserve_activation(manager.slugify(folder))
                    manager.release_operation_lock(DATA_DIR)
                    operation_locked = False
                    enqueue_command("world.activate", slot=manager.slugify(folder))
                    self.render_index("Welt wurde registriert und Aktivierung wurde angefordert.", tab="worlds")
                else:
                    self.render_index("Welt wurde registriert.", tab="worlds")
                return
            safe_world = str(unquote(world or form.get("world") or "")).strip()
            if not safe_world:
                self.render_index("Keine Welt ausgewaehlt.", tab="worlds")
                return
            if action == "activate":
                clear_autorefresh_disabled()
                write_control_state("starting")
                write_pending_slot(safe_world)
                activation_reservation = manager.reserve_activation(safe_world)
                manager.release_operation_lock(DATA_DIR)
                operation_locked = False
                enqueue_command("world.activate", slot=safe_world)
                self.render_index("Weltwechsel wurde angefordert.", tab="worlds")
            elif action == "archive":
                manager.set_archived(options, DATA_DIR, safe_world, True)
                write_options(manager.reconcile_options(options, DATA_DIR)["options"])
                self.render_index("Welt wurde archiviert.", tab="worlds")
            elif action == "unarchive":
                manager.set_archived(options, DATA_DIR, safe_world, False)
                write_options(manager.reconcile_options(options, DATA_DIR)["options"])
                self.render_index("Welt wurde reaktiviert.", tab="worlds")
            elif action == "delete":
                manager.delete_to_trash(options, DATA_DIR, safe_world)
                write_options(manager.reconcile_options(options, DATA_DIR)["options"])
                self.render_index("Welt wurde in den Papierkorb verschoben.", tab="worlds")
            elif action == "backup":
                entry = manager.find_world(options, DATA_DIR, safe_world)
                enqueue_command("backup_now", slot=str((entry or {}).get("folder") or safe_world))
                self.render_index("Weltbackup wurde angefordert.", tab="worlds")
            elif action == "export":
                result = manager.export_world(options, DATA_DIR, safe_world, rcon=rcon_command)
                self.render_index(f"Welt wurde exportiert: {html.escape(result.get('path', ''))}", tab="worlds")
            else:
                self.render_index("Unbekannte Welt-Aktion.", tab="worlds")
        except Exception as exc:
            self.render_index(f"Welt-Aktion fehlgeschlagen: {exc}", tab="worlds")
        finally:
            try:
                if activation_reservation is not None:
                    activation_reservation.unlink()
            finally:
                if operation_locked:
                    manager.release_operation_lock(DATA_DIR)

    def jar_action(self, action, name=""):
        if not self.require_jar_admin():
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        if action == "disable":
            try:
                disable_plugin_jar(unquote(name))
                self.render_index(f"{Path(name).name}: Deaktivierung fuer den naechsten Serverstart vorgemerkt.", tab="plugins")
            except Exception as exc:
                self.render_index(f"Plugin-JAR konnte nicht deaktiviert werden: {exc}", tab="plugins")
            return
        self.render_index("Unbekannte JAR-Aktion.", tab="plugins")

    def autorefresh_action(self):
        options = load_options()
        if not self.is_admin(options):
            self.render_index("Auto-Refresh kann nur im Adminmodus geaendert werden.", tab="admin")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        if "disable_autorefresh" in form:
            write_autorefresh_disabled(300)
            self.render_index("Auto-Refresh ist fuer 5 Minuten pausiert.", tab="admin")
        else:
            clear_autorefresh_disabled()
            self.render_index("Auto-Refresh ist wieder aktiv.", tab="admin")

    def bedrock_action(self, action):
        options = load_options()
        if not self.is_admin(options):
            self.render_index("Bedrock-Steuerung ist nur im Adminmodus verfuegbar.", tab="dashboard")
            return
        form = parse_urlencoded_form(self)
        if form is None:
            return
        if action == "enable":
            options["bedrock_enabled"] = True
            write_options(options)
            self.render_index("Bedrock wurde aktiviert. Bitte Minecraft neu starten, damit Geyser/Floodgate vorbereitet werden.", tab="dashboard")
        elif action == "disable":
            options["bedrock_enabled"] = False
            write_options(options)
            self.render_index("Bedrock wurde deaktiviert. Bitte Minecraft neu starten, damit Geyser/Floodgate verschoben werden.", tab="dashboard")
        elif action == "restart":
            clear_autorefresh_disabled()
            write_control_state("starting")
            enqueue_command("restart")
            self.render_index("Minecraft-Neustart wurde angefordert, um Bedrock-Aenderungen anzuwenden.", tab="dashboard")
        else:
            self.render_index("Unbekannte Bedrock-Aktion.", tab="dashboard")

    def request_world_activation(self, slot):
        manager = load_world_manager_module()
        reservation = None
        try:
            if not manager.acquire_operation_lock(DATA_DIR):
                raise RuntimeError("Eine Welt-Aktion laeuft bereits. Bitte kurz warten.")
            try:
                reservation = manager.reserve_activation(slot)
                write_pending_slot(slot)
            finally:
                manager.release_operation_lock(DATA_DIR)
            enqueue_command("world.activate", slot=slot)
            return True
        except Exception as exc:
            self.render_index(f"Welt-Aktion fehlgeschlagen: {exc}")
            return False
        finally:
            if reservation is not None:
                reservation.unlink()

    def handle_command(self, action, slot=""):
        if action == "start":
            clear_autorefresh_disabled()
            write_control_state("starting")
            slot = slot.strip()
            if slot:
                if not self.request_world_activation(slot):
                    return
            else:
                enqueue_command("start")
            self.redirect_home()
        elif action == "stop":
            write_control_state("stopping")
            enqueue_command("stop")
            self.redirect_home()
        elif action == "restart":
            clear_autorefresh_disabled()
            write_control_state("starting")
            enqueue_command("restart")
            self.redirect_home()
        elif action in {"world", "world_slot"}:
            slot = slot.strip()
            if slot:
                clear_autorefresh_disabled()
                write_control_state("starting")
                if not self.request_world_activation(slot):
                    return
                self.redirect_home()
            else:
                self.render_index("Ungueltige Welt.")
        else:
            self.render_index("Unbekannter Befehl.")

    def save_config(self):
        form = parse_urlencoded_form(self)
        if form is None:
            return
        try:
            options = load_options()
            if not self.is_admin(options):
                self.render_index("Konfiguration ist nur im Adminmodus verfuegbar.")
                return
            return_tab = str(form.get("return_tab") or "").strip().lower()
            if return_tab not in {"dashboard", "players", "rights", "challenges", "security", "alerts", "kickconfig", "systemmessages", "backup", "worlds", "plugins", "mods", "admin"}:
                return_tab = "admin"
            updates = coerce_config_updates(form, options)
            if updates:
                options.update(updates)
                if return_tab == "admin":
                    result = write_options(options, raise_on_error=False)
                    if not result["saved"]:
                        self.render_index(admin_save_message(result), tab="admin")
                        return
                else:
                    write_options(options)
            new_password = updates.get("ingress_admin_password", "")
            cookie_header = set_cookie_header(make_admin_cookie(new_password)) if new_password else ""
            message = "Konfiguration gespeichert. Aenderungen wirken beim naechsten Serverstart oder Neustart." if updates else "Keine Änderungen zu speichern."
            if return_tab == "admin":
                message = admin_save_message(result) if updates else "Speichern: Keine Änderungen zu speichern. Supervisor: nicht übernommen – keine Änderungen zu übertragen."
            self.render_index(
                message,
                cookie_header=cookie_header,
                tab=return_tab,
            )
        except Exception as exc:
            self.render_index(f"Konfiguration konnte nicht gespeichert werden: {exc}", tab="admin")

    def upload(self, folder):
        if not self.require_jar_admin():
            return
        folder = folder_key(folder)
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_UPLOAD_BYTES:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        content_type = self.headers.get("Content-Type", "")
        boundary_match = re.search(r"boundary=([^;]+)", content_type)
        if not boundary_match:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        body = self.rfile.read(length)
        uploaded = 0
        folder_dir(folder).mkdir(parents=True, exist_ok=True)
        for filename, content in parse_multipart(body, boundary_match.group(1).encode("utf-8")):
            target = plugin_path(folder, filename)
            if target is None:
                continue
            if folder == "plugins":
                try:
                    _plugin_service.stage(DATA_DIR, content, hashlib.sha512(content).hexdigest(),
                                          "browser-upload", explicit=True)
                except Exception as exc:
                    self.render_index(f"Upload fehlgeschlagen: {exc}", folder=folder, tab=folder)
                    return
            else:
                tmp = target.with_suffix(target.suffix + ".uploading")
                tmp.write_bytes(content)
                tmp.replace(target)
            uploaded += 1
        self.render_index(("Plugin-Installation fuer den naechsten Serverstart vorgemerkt." if folder == "plugins" else "Upload abgeschlossen.") if uploaded else "Keine gueltige .jar-Datei gefunden.", folder=folder, tab=folder)

    def delete(self, folder, name):
        if not self.require_jar_admin():
            return
        folder = folder_key(folder)
        path = plugin_path(folder, unquote(name))
        if path and path.is_file():
            if folder == "plugins":
                plugin_id = _plugin_service.identity(path)
                if not plugin_id:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                _plugin_service.disable(DATA_DIR, plugin_id, user=True)
            else:
                path.unlink()
            self.render_index("Plugin fuer den naechsten Serverstart deaktiviert vorgemerkt." if folder == "plugins" else "Datei geloescht.", folder=folder, tab=folder)
        else:
            self.render_index("Datei nicht gefunden.", folder=folder, tab=folder)

    def download(self, folder, name):
        path = plugin_path(folder_key(folder), unquote(name))
        if not path or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/java-archive")
        self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.send_header("Content-Length", str(path.stat().st_size))
        self.end_headers()
        with path.open("rb") as handle:
            shutil.copyfileobj(handle, self.wfile)

    def log_message(self, fmt, *args):
        print(f"[plugin-browser] {self.address_string()} {fmt % args}", flush=True)


def main():
    port = int(os.environ.get("MINECRAFT_PLUGIN_BROWSER_PORT", "8099"))
    for configured in FOLDERS.values():
        configured.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", port), PluginBrowser)
    print(f"[plugin-browser] Serving {DATA_DIR}/plugins and {DATA_DIR}/mods on port {port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
import argparse
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location("bedrock_plugin_service", Path(__file__).with_name("plugin_service.py"))
plugin_service = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plugin_service)

try:
    import yaml
except ImportError:  # pragma: no cover - the add-on image installs python3-yaml
    yaml = None


GEYSER_JAR = "Geyser-Spigot.jar"
FLOODGATE_JAR = "floodgate-spigot.jar"
GEYSER_PATTERNS = (r"^Geyser(?:-Spigot)?(?:[-_.].*)?\.jar$",)
FLOODGATE_PATTERNS = (r"^floodgate(?:-spigot)?(?:[-_.].*)?\.jar$",)


def log(message):
    print(f"[bedrock] {message}", flush=True)


def valid_udp_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError):
        return False
    return 1 <= port <= 65535


def plugin_matches(path, patterns):
    return any(re.match(pattern, path.name, re.IGNORECASE) for pattern in patterns)


def find_plugin(directory, patterns):
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob("*.jar"), key=lambda item: item.name.lower()):
        if plugin_matches(path, patterns):
            return path
    return None


def download_if_missing(target, url, label):
    if target.is_file() and plugin_service.identity(target):
        return target
    # Same SHA-512/descriptor gate as browser, security and startup sources.
    plugin_service.stage_remote(target.parent.parent, url, "LATEST")
    return target


def backup_once(path):
    backup = path.with_name(path.name + ".bak")
    if path.is_file() and not backup.exists():
        shutil.copy2(path, backup)


def load_yaml_map(path):
    if yaml is None:
        raise RuntimeError("PyYAML is required to configure Geyser")
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise RuntimeError(f"{path} must contain a YAML mapping")
    return data


def write_yaml_map(path, data):
    if yaml is None:
        raise RuntimeError("PyYAML is required to configure Geyser")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, default_flow_style=False, allow_unicode=True, sort_keys=False)


def configure_geyser_config(path, port):
    backup_once(path)
    config = load_yaml_map(path)
    changed = False

    bedrock = config.setdefault("bedrock", {})
    if not isinstance(bedrock, dict):
        bedrock = {}
        config["bedrock"] = bedrock
        changed = True
    if bedrock.get("address") != "0.0.0.0":
        bedrock["address"] = "0.0.0.0"
        changed = True
    if bedrock.get("port") != int(port):
        bedrock["port"] = int(port)
        changed = True

    if isinstance(config.get("java"), dict):
        auth_section = config["java"]
    elif isinstance(config.get("remote"), dict):
        auth_section = config["remote"]
    else:
        auth_section = config.setdefault("java", {})
        changed = True
    if auth_section.get("auth-type") != "floodgate":
        auth_section["auth-type"] = "floodgate"
        changed = True

    if changed or not path.exists():
        write_yaml_map(path, config)
    return changed


def disable(data_dir, controlled_start=False):
    for plugin_id in ("geyser-spigot", "floodgate"):
        if plugin_service.inventory(data_dir, plugin_id):
            plugin_service.disable(data_dir, plugin_id, user=False)
    if controlled_start:
        plugin_service.apply_pending(data_dir, controlled_start=True)
    return {"enabled": False, "state": "disabled", "message": "Bedrock support disabled"}


def prepare(data_dir, port, version="LATEST", controlled_start=False):
    if not valid_udp_port(port):
        raise RuntimeError("UDP port configuration is invalid")
    for plugin_id, slug in (("geyser-spigot", "geyser"), ("floodgate", "floodgate")):
        record = plugin_service.status(data_dir, plugin_id)
        if record.get("user_disabled"):
            raise RuntimeError(f"{plugin_id}: vom Nutzer deaktiviert")
        if not plugin_service.inventory(data_dir, plugin_id) and not record.get("pending"):
            if not plugin_service.restore(data_dir, plugin_id):
                reference = plugin_service.resolve_modrinth(slug, version)
                url, fragment = plugin_service.urllib.parse.urldefrag(reference)
                sha512 = plugin_service.urllib.parse.parse_qs(fragment)["sha512"][0]
                plugin_service.stage(data_dir, plugin_service.remote_bytes(url), sha512, url,
                                     managed=True, expected_id=plugin_id)
    if controlled_start:
        plugin_service.apply_pending(data_dir, controlled_start=True)
        configure_geyser_config(data_dir / "plugins/Geyser-Spigot/config.yml", int(port))
    jars = {key: plugin_service.inventory(data_dir, key) for key in ("geyser-spigot", "floodgate")}
    return {"enabled": True, "state": "prepared" if controlled_start else "pending",
            "geyser": "installed" if jars["geyser-spigot"] else "pending",
            "floodgate": "installed" if jars["floodgate"] else "pending",
            "geyser_jar": jars["geyser-spigot"][0].name if jars["geyser-spigot"] else None,
            "floodgate_jar": jars["floodgate"][0].name if jars["floodgate"] else None,
            "udp_port": int(port), "auth": "floodgate", "message": "Bedrock support prepared"}


def read_latest_log(data_dir, max_bytes=250_000):
    path = data_dir / "logs" / "latest.log"
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        if path.stat().st_size > max_bytes:
            handle.seek(-max_bytes, os.SEEK_END)
        return handle.read().decode("utf-8", errors="replace")


def check(data_dir, port):
    latest = read_latest_log(data_dir)
    geyser_loaded = bool(re.search(r"\[Geyser-Spigot\].*(Started Geyser|Done|Enabling)", latest, re.IGNORECASE))
    floodgate_loaded = bool(re.search(r"\[floodgate\].*(Enabling floodgate|enabled)", latest, re.IGNORECASE))
    udp_started = bool(re.search(rf"\[Geyser-Spigot\].*UDP port {int(port)}", latest, re.IGNORECASE))
    errors = []
    for line in latest.splitlines()[-300:]:
        if ("[Geyser-Spigot]" in line or "[floodgate]" in line) and re.search(r"\b(ERROR|SEVERE|Exception)\b", line, re.IGNORECASE):
            errors.append(line[-240:])
    state = "active" if geyser_loaded and floodgate_loaded and (udp_started or geyser_loaded) and not errors else "error"
    return {
        "enabled": True,
        "state": state,
        "geyser": "active" if geyser_loaded else "missing",
        "floodgate": "active" if floodgate_loaded else "missing",
        "udp_port": int(port),
        "auth": "floodgate",
        "message": errors[0] if errors else ("Bedrock support active" if state == "active" else "Geyser or Floodgate not confirmed in logs"),
        "errors": errors[:5],
    }


def write_status(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "disable", "check"])
    parser.add_argument("--data-dir", default=os.environ.get("MC_DATA_DIR", "/media/minecraft-java"))
    parser.add_argument("--port", default=os.environ.get("BEDROCK_PORT", "19132"))
    parser.add_argument("--status-file", default=os.environ.get("BEDROCK_STATUS_FILE", "/tmp/ha-minecraft-bedrock-status.json"))
    parser.add_argument("--controlled-start", action="store_true")
    parser.add_argument("--minecraft-version", default="LATEST")
    parser.add_argument("--delay", type=int, default=0)
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    status_file = Path(args.status_file)
    if args.delay:
        time.sleep(args.delay)
    try:
        if args.action == "prepare":
            payload = prepare(data_dir, args.port, args.minecraft_version, args.controlled_start)
        elif args.action == "disable":
            payload = disable(data_dir, args.controlled_start)
        else:
            payload = check(data_dir, args.port)
        write_status(status_file, payload)
    except Exception as exc:
        payload = {"enabled": args.action != "disable", "state": "error", "message": str(exc)}
        write_status(status_file, payload)
        log(f"ERROR: {exc}")
        if args.action == "prepare":
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

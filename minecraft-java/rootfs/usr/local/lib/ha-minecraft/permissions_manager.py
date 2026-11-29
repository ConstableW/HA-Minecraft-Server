#!/usr/bin/env python3
import json
import re
import time
import uuid
import zipfile
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


STATE_VERSION = 1
CRITICAL_PERMISSIONS = {
    "*",
    "luckperms.*",
    "minecraft.command.op",
    "minecraft.command.stop",
    "minecraft.command.reload",
}
CRITICAL_PREFIXES = ("luckperms.", "bukkit.command.", "minecraft.command.")
SAFE_GROUP = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SAFE_PERMISSION = re.compile(r"^[A-Za-z0-9_.*:-]+(?:\.[A-Za-z0-9_.*:-]+)*$")
SAFE_DURATION = re.compile(r"^[0-9]+[smhdwMy]?$")


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def data_paths(data_dir):
    root = Path(data_dir)
    state = root / "permissions"
    lp = root / "plugins" / "LuckPerms"
    return {
        "data": root,
        "state": state,
        "state_file": state / "permissions-state.json",
        "audit": state / "permissions-audit.jsonl",
        "luckperms": lp,
        "groups_dir": lp / "yaml-storage" / "groups",
        "users_dir": lp / "yaml-storage" / "users",
        "plugins": root / "plugins",
    }


def read_json(path, default):
    source = Path(path)
    if not source.is_file():
        return default.copy() if isinstance(default, dict) else list(default)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default.copy() if isinstance(default, dict) else list(default)
    return data if isinstance(data, type(default)) else (default.copy() if isinstance(default, dict) else list(default))


def atomic_write_json(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(target)


def append_audit(paths, entry):
    payload = dict(entry)
    payload.setdefault("timestamp", now_iso())
    payload.setdefault("audit_id", str(uuid.uuid4()))
    paths["audit"].parent.mkdir(parents=True, exist_ok=True)
    with paths["audit"].open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    return payload


def load_state(paths):
    state = read_json(paths["state_file"], {"version": STATE_VERSION, "profile_groups": {}, "titles": {}, "sync": {}})
    state.setdefault("profile_groups", {})
    state.setdefault("titles", {})
    state.setdefault("sync", {})
    return state


def save_state(paths, state):
    state["version"] = STATE_VERSION
    atomic_write_json(paths["state_file"], state)


def luckperms_available(paths):
    jar_exists = any(paths["plugins"].glob("*LuckPerms*.jar")) if paths["plugins"].is_dir() else False
    return paths["luckperms"].is_dir() or jar_exists


def ensure_yaml_storage_config(paths, force=False):
    config = paths["luckperms"] / "config.yml"
    config.parent.mkdir(parents=True, exist_ok=True)
    if not config.is_file():
        config.write_text("storage-method: yaml\n", encoding="utf-8")
        return {"changed": True, "status": "created", "message": "LuckPerms YAML-Storage wurde vorbereitet."}
    text = config.read_text(encoding="utf-8-sig")
    if re.search(r"(?mi)^\s*storage-method\s*:\s*yaml\s*$", text):
        return {"changed": False, "status": "already_yaml", "message": "LuckPerms nutzt bereits YAML-Storage."}
    if re.search(r"(?mi)^\s*storage-method\s*:", text):
        if not force:
            return {
                "changed": False,
                "status": "existing_non_yaml",
                "message": "LuckPerms nutzt einen anderen Storage. Explizite Umstellung erforderlich.",
            }
        updated = re.sub(r"(?mi)^(\s*storage-method\s*:\s*).*$", r"\1yaml", text, count=1)
        config.write_text(updated, encoding="utf-8")
        return {"changed": True, "status": "changed_to_yaml", "message": "LuckPerms Storage wurde auf YAML gesetzt."}
    suffix = "" if text.endswith("\n") else "\n"
    config.write_text(text + suffix + "storage-method: yaml\n", encoding="utf-8")
    return {"changed": True, "status": "appended", "message": "LuckPerms YAML-Storage wurde in der Config ergaenzt."}


def ensure_log_notify_disabled(paths):
    config = paths["luckperms"] / "config.yml"
    config.parent.mkdir(parents=True, exist_ok=True)
    text = config.read_text(encoding="utf-8-sig") if config.is_file() else ""
    if re.search(r"(?mi)^\s*log-notify\s*:\s*false\s*$", text):
        return {"changed": False, "status": "already_disabled", "message": "LuckPerms Chat-Notifications sind bereits deaktiviert."}
    if re.search(r"(?mi)^\s*log-notify\s*:", text):
        text = re.sub(r"(?mi)^(\s*log-notify\s*:\s*).*$", r"\1false", text, count=1)
        config.write_text(text, encoding="utf-8")
        return {"changed": True, "status": "changed_to_false", "message": "LuckPerms Chat-Notifications wurden deaktiviert."}
    suffix = "" if not text or text.endswith("\n") else "\n"
    config.write_text(text + suffix + "log-notify: false\n", encoding="utf-8")
    return {"changed": True, "status": "appended", "message": "LuckPerms Chat-Notifications wurden in der Config deaktiviert."}


def read_yaml(path):
    if not Path(path).is_file():
        return {}
    text = Path(path).read_text(encoding="utf-8-sig")
    if yaml is not None:
        try:
            data = yaml.safe_load(text) or {}
        except Exception:
            data = {}
        if isinstance(data, dict):
            return data
    data = {}
    current_key = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line.startswith((" ", "\t")) and ":" in line:
            key, value = line.split(":", 1)
            current_key = key.strip()
            value = value.strip()
            data[current_key] = [] if value == "" else value.strip("'\"")
            continue
        if current_key and stripped.startswith("- "):
            if not isinstance(data.get(current_key), list):
                data[current_key] = []
            data[current_key].append(stripped[2:].strip().strip("'\""))
    return data if isinstance(data, dict) else {}


def normalize_nodes(raw):
    nodes = []
    if isinstance(raw, list):
        source = raw
    elif isinstance(raw, dict):
        source = raw.values()
    else:
        source = []
    for item in source:
        if isinstance(item, str):
            node = {"node": item, "value": not item.startswith("-"), "expiry": 0, "contexts": {}}
            if item.startswith("-"):
                node["node"] = item[1:]
            nodes.append(node)
        elif isinstance(item, dict):
            node_text = str(item.get("permission") or item.get("node") or item.get("key") or "").strip()
            if not node_text:
                continue
            nodes.append(
                {
                    "node": node_text,
                    "value": bool(item.get("value", True)),
                    "expiry": int(item.get("expiry") or item.get("expires") or 0),
                    "contexts": item.get("context") or item.get("contexts") or {},
                }
            )
    return nodes


def node_matches_group(node, group):
    return str(node.get("node") or "").lower() == f"group.{group}".lower() and bool(node.get("value", True))


def group_meta_from_nodes(nodes):
    parents = []
    permissions = []
    prefix = ""
    suffix = ""
    weight = 0
    for node in nodes:
        text = str(node.get("node") or "")
        lowered = text.lower()
        if lowered.startswith("group."):
            parents.append(text.split(".", 1)[1])
        elif lowered.startswith("prefix."):
            parts = text.split(".", 2)
            if len(parts) == 3:
                prefix = parts[2]
        elif lowered.startswith("suffix."):
            parts = text.split(".", 2)
            if len(parts) == 3:
                suffix = parts[2]
        elif lowered.startswith("weight."):
            try:
                weight = int(text.split(".", 1)[1])
            except (ValueError, IndexError):
                pass
        else:
            permissions.append(node)
    return parents, permissions, prefix, suffix, weight


def classify_group(name, permissions, parents):
    lowered = str(name or "").lower()
    if lowered in {"default", "admin", "owner", "mod", "moderator"}:
        return "system" if lowered == "default" else "admin"
    if lowered == "challenge_winner":
        return "challenge_group"
    if lowered == "challenge_fly":
        return "temporary_reward_group"
    if any(str(node.get("node") or "").startswith("luckperms.") or str(node.get("node") or "") == "*" for node in permissions):
        return "admin"
    if parents:
        return "normal"
    return "normal"


def parse_groups(paths):
    groups = {}
    if not paths["groups_dir"].is_dir():
        return groups
    for group_file in sorted(list(paths["groups_dir"].glob("*.yml")) + list(paths["groups_dir"].glob("*.yaml"))):
        data = read_yaml(group_file)
        name = str(data.get("name") or group_file.stem).strip()
        nodes = normalize_nodes(data.get("permissions") or data.get("nodes") or [])
        parents, permissions, prefix, suffix, weight = group_meta_from_nodes(nodes)
        groups[name] = {
            "name": name,
            "display_name": str(data.get("display-name") or data.get("display_name") or name),
            "weight": int(data.get("weight") or weight or 0),
            "parents": parents,
            "permissions": permissions,
            "prefix": str(data.get("prefix") or prefix or ""),
            "suffix": str(data.get("suffix") or suffix or ""),
            "members": [],
            "temporary_members": [],
            "managed_by": "LuckPerms",
            "status": "external",
        }
        groups[name]["type"] = classify_group(name, permissions, parents)
    return groups


def parse_user_memberships(paths, groups):
    if not paths["users_dir"].is_dir():
        return
    for user_file in sorted(list(paths["users_dir"].glob("*.yml")) + list(paths["users_dir"].glob("*.yaml"))):
        data = read_yaml(user_file)
        uuid_value = str(data.get("uuid") or user_file.stem)
        username = str(data.get("username") or data.get("name") or uuid_value[:12])
        nodes = normalize_nodes(data.get("permissions") or data.get("nodes") or [])
        primary = str(data.get("primary-group") or data.get("primary_group") or "")
        for group_name, group in groups.items():
            for node in nodes:
                if node_matches_group(node, group_name):
                    member = {"uuid": uuid_value, "name": username, "primary": primary == group_name, "expiry": int(node.get("expiry") or 0)}
                    if member["expiry"] > 0:
                        group["temporary_members"].append(member)
                    else:
                        group["members"].append(member)


def list_groups(paths):
    groups = parse_groups(paths)
    parse_user_memberships(paths, groups)
    for group in groups.values():
        group["member_count"] = len(group.get("members") or [])
        group["temporary_member_count"] = len(group.get("temporary_members") or [])
        group["permission_count"] = len(group.get("permissions") or [])
    return sorted(groups.values(), key=lambda item: item["name"].lower())


def read_audit(paths, limit=200):
    if not paths["audit"].is_file():
        return []
    rows = []
    try:
        for line in paths["audit"].read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rows.append(json.loads(line))
    except (OSError, json.JSONDecodeError):
        return []
    return rows[-int(limit):][::-1]


def safe_group(name):
    value = str(name or "").strip()
    return value if SAFE_GROUP.fullmatch(value) else ""


def safe_permission(node):
    value = str(node or "").strip()
    return value if SAFE_PERMISSION.fullmatch(value) else ""


def is_critical_permission(node):
    value = str(node or "").strip().lower()
    return value in CRITICAL_PERMISSIONS or any(value.startswith(prefix) for prefix in CRITICAL_PREFIXES)


def validate_group_permission(group, node, value=True, allow_critical=False):
    group_name = safe_group(group)
    permission = safe_permission(node)
    errors = []
    warnings = []
    if not group_name:
        errors.append("Ungueltige Gruppe.")
    if not permission:
        errors.append("Ungueltige Permission.")
    if permission == "*" and not allow_critical:
        errors.append("Wildcard-Permission ist blockiert.")
    if group_name.lower() == "default" and is_critical_permission(permission):
        errors.append("Kritische Permissions duerfen nicht an default vergeben werden.")
    if is_critical_permission(permission) and not allow_critical:
        errors.append("Kritische Permission blockiert.")
    if permission and permission not in CRITICAL_PERMISSIONS and is_critical_permission(permission):
        warnings.append("Permission ist kritisch und benoetigt besondere Kontrolle.")
    return {"valid": not errors, "errors": errors, "warnings": warnings, "group": group_name, "permission": permission, "value": bool(value)}


def rcon_lp_command(options, command_runner, command):
    if command_runner is None:
        return {"sent": False, "reason": "no command runner"}
    result = command_runner(options, command)
    if isinstance(result, dict):
        return result
    return {"sent": True, "result": result}


def account_target(account):
    return str(account.get("uuid") or account.get("server_name") or account.get("name") or "").strip()


def add_profile_to_group(paths, options, command_runner, profile, group, duration="", actor="ingress", source="profile"):
    group_name = safe_group(group)
    if not group_name:
        raise ValueError("Ungueltige Gruppe.")
    duration = str(duration or "").strip()
    if duration and not SAFE_DURATION.fullmatch(duration):
        raise ValueError("Ungueltige Dauer.")
    state = load_state(paths)
    profile_id = str(profile.get("profile_id") or "")
    assignment = {"group": group_name, "duration": duration, "source": source, "updated_at": now_iso(), "status": "pending"}
    state.setdefault("profile_groups", {}).setdefault(profile_id, {})
    results = []
    success = 0
    for account in profile.get("accounts") or []:
        target = account_target(account)
        if not target:
            results.append({"account": account, "status": "failed", "reason": "missing uuid/name"})
            continue
        command = f"lp user {target} parent addtemp {group_name} {duration}" if duration else f"lp user {target} parent add {group_name}"
        result = rcon_lp_command(options, command_runner, command)
        ok = bool(result.get("sent"))
        success += 1 if ok else 0
        results.append({"account": target, "status": "synced" if ok else "failed", "result": result})
    assignment["status"] = "synced" if success == len(profile.get("accounts") or []) and success > 0 else ("partial" if success else "failed")
    assignment["accounts"] = results
    state["profile_groups"][profile_id][group_name] = assignment
    save_state(paths, state)
    append_audit(paths, {"actor": actor, "source": source, "action": "add_profile_to_group", "target": group_name, "profile_id": profile_id, "result": assignment["status"], "after": assignment})
    return assignment


def remove_profile_from_group(paths, options, command_runner, profile, group, actor="ingress"):
    group_name = safe_group(group)
    if not group_name:
        raise ValueError("Ungueltige Gruppe.")
    state = load_state(paths)
    profile_id = str(profile.get("profile_id") or "")
    results = []
    success = 0
    for account in profile.get("accounts") or []:
        target = account_target(account)
        if not target:
            results.append({"account": account, "status": "failed", "reason": "missing uuid/name"})
            continue
        result = rcon_lp_command(options, command_runner, f"lp user {target} parent remove {group_name}")
        ok = bool(result.get("sent"))
        success += 1 if ok else 0
        results.append({"account": target, "status": "synced" if ok else "failed", "result": result})
    profile_groups = state.setdefault("profile_groups", {}).setdefault(profile_id, {})
    before = profile_groups.pop(group_name, None)
    save_state(paths, state)
    status = "synced" if success == len(profile.get("accounts") or []) and success > 0 else ("partial" if success else "failed")
    append_audit(paths, {"actor": actor, "source": "profile", "action": "remove_profile_from_group", "target": group_name, "profile_id": profile_id, "result": status, "before": before, "after": {"accounts": results}})
    return {"status": status, "accounts": results}


def set_group_permission(paths, options, command_runner, group, node, value=True, actor="ingress", allow_critical=False):
    validation = validate_group_permission(group, node, value, allow_critical)
    if not validation["valid"]:
        append_audit(paths, {"actor": actor, "action": "set_group_permission", "target": group, "permission": node, "result": "blocked", "errors": validation["errors"]})
        raise ValueError("; ".join(validation["errors"]))
    command = f"lp group {validation['group']} permission set {validation['permission']} {'true' if value else 'false'}"
    result = rcon_lp_command(options, command_runner, command)
    append_audit(paths, {"actor": actor, "action": "set_group_permission", "target": validation["group"], "permission": validation["permission"], "value": value, "result": "synced" if result.get("sent") else "failed", "after": result})
    return {"validation": validation, "result": result}


def set_permission_for_groups(paths, options, command_runner, groups, node, value=True, actor="ingress", allow_critical=False, source="command_registry"):
    if isinstance(groups, str):
        group_names = [item.strip() for item in re.split(r"[,;\s]+", groups) if item.strip()]
    else:
        group_names = [str(item).strip() for item in groups or [] if str(item).strip()]
    group_names = list(dict.fromkeys(group_names))
    if not group_names:
        raise ValueError("Mindestens eine Gruppe auswaehlen.")
    results = []
    for group in group_names:
        result = set_group_permission(paths, options, command_runner, group, node, value, actor, allow_critical)
        results.append({"group": group, "result": result})
    append_audit(paths, {"actor": actor, "source": source, "action": "set_permission_for_groups", "target": ",".join(group_names), "permission": node, "value": value, "result": "synced", "after": results})
    return results


def create_group(paths, options, command_runner, group, actor="ingress"):
    group_name = safe_group(group)
    if not group_name:
        raise ValueError("Ungueltige Gruppe.")
    result = rcon_lp_command(options, command_runner, f"lp creategroup {group_name}")
    append_audit(paths, {"actor": actor, "action": "create_group", "target": group_name, "result": "synced" if result.get("sent") else "failed", "after": result})
    return result


def command_registry(data_dir):
    commands = {}
    plugin_dir = Path(data_dir) / "plugins"
    if not plugin_dir.is_dir():
        return []
    for jar in sorted(plugin_dir.glob("*.jar"), key=lambda item: item.name.lower()):
        try:
            with zipfile.ZipFile(jar) as archive:
                if "plugin.yml" not in archive.namelist():
                    continue
                raw = archive.read("plugin.yml").decode("utf-8", errors="replace")
                payload = yaml.safe_load(raw) if yaml is not None else {}
        except Exception:
            continue
        plugin_name = str((payload or {}).get("name") or jar.stem)
        for command_name, command_data in ((payload or {}).get("commands") or {}).items():
            if not isinstance(command_data, dict):
                command_data = {}
            permission = str(command_data.get("permission") or "")
            commands[str(command_name)] = {
                "command": f"/{command_name}",
                "aliases": command_data.get("aliases") or [],
                "plugin": plugin_name,
                "description": str(command_data.get("description") or ""),
                "syntax": str(command_data.get("usage") or ""),
                "permission": permission,
                "detection": "safe" if permission else "unknown",
            }
    return sorted(commands.values(), key=lambda item: item["command"].lower())


def effective_permissions(profile, groups):
    group_by_name = {group["name"].lower(): group for group in groups}
    sources = {}
    profile_group_names = set()
    for group in groups:
        for member in (group.get("members") or []) + (group.get("temporary_members") or []):
            member_uuid = str(member.get("uuid") or "").lower()
            for account in profile.get("accounts") or []:
                if member_uuid and member_uuid == str(account.get("uuid") or "").lower():
                    profile_group_names.add(group["name"].lower())
    for group_name in sorted(profile_group_names):
        group = group_by_name.get(group_name)
        if not group:
            continue
        for node in group.get("permissions") or []:
            permission = str(node.get("node") or "")
            if not permission:
                continue
            sources.setdefault(permission, []).append({"group": group["name"], "value": bool(node.get("value", True)), "contexts": node.get("contexts") or {}})
    rows = []
    for permission, entries in sources.items():
        values = {entry["value"] for entry in entries}
        rows.append(
            {
                "permission": permission,
                "effective": "conflict" if len(values) > 1 else ("allowed" if True in values else "denied"),
                "sources": entries,
                "critical": is_critical_permission(permission),
            }
        )
    return sorted(rows, key=lambda item: item["permission"].lower())


def ensure_managed_challenge_groups(paths, options, command_runner, actor="ingress"):
    results = []
    for group in ("challenge_winner", "challenge_fly"):
        results.append({"group": group, "result": create_group(paths, options, command_runner, group, actor)})
    try:
        results.append({"group": "challenge_fly", "permission": set_group_permission(paths, options, command_runner, "challenge_fly", "essentials.fly", True, actor, False)})
    except ValueError as exc:
        results.append({"group": "challenge_fly", "error": str(exc)})
    return results


def rotate_challenge_winner(paths, options, command_runner, old_profile, new_profile, actor="challenge_system"):
    if not new_profile:
        return {"rotated": False, "reason": "no unique winner"}
    if old_profile:
        remove_profile_from_group(paths, options, command_runner, old_profile, "challenge_winner", actor)
    winner = add_profile_to_group(paths, options, command_runner, new_profile, "challenge_winner", "", actor, "challenge_system")
    fly = add_profile_to_group(paths, options, command_runner, new_profile, "challenge_fly", "7d", actor, "challenge_system")
    append_audit(paths, {"actor": actor, "action": "rotate_challenge_winner", "target": "challenge_winner", "profile_id": new_profile.get("profile_id"), "result": winner.get("status"), "after": {"winner": winner, "fly": fly}})
    return {"rotated": True, "winner": winner, "fly": fly}


def rotate_exclusive_winner(paths, options, command_runner, profiles, winner_profile_id, actor="challenge_system"):
    winner = None
    previous = []
    state = load_state(paths)
    for profile in profiles or []:
        profile_id = str(profile.get("profile_id") or "")
        if profile_id == str(winner_profile_id or ""):
            winner = profile
        if "challenge_winner" in (state.get("profile_groups", {}).get(profile_id, {}) or {}) and profile_id != str(winner_profile_id or ""):
            previous.append(profile)
    if not winner:
        return {"rotated": False, "reason": "winner profile not found"}
    for profile in previous:
        remove_profile_from_group(paths, options, command_runner, profile, "challenge_winner", actor)
    winner_assignment = add_profile_to_group(paths, options, command_runner, winner, "challenge_winner", "", actor, "challenge_system")
    fly_assignment = add_profile_to_group(paths, options, command_runner, winner, "challenge_fly", "7d", actor, "challenge_system")
    append_audit(paths, {"actor": actor, "action": "rotate_exclusive_winner", "target": "challenge_winner", "profile_id": winner_profile_id, "result": winner_assignment.get("status"), "after": {"winner": winner_assignment, "fly": fly_assignment}})
    return {"rotated": True, "winner": winner_assignment, "fly": fly_assignment, "previous_count": len(previous)}


def overview(paths, profiles=None):
    groups = list_groups(paths)
    state = load_state(paths)
    profile_rows = []
    for profile in profiles or []:
        assigned = state.get("profile_groups", {}).get(profile.get("profile_id"), {})
        effective = effective_permissions(profile, groups)
        profile_rows.append(
            {
                "profile_id": profile.get("profile_id"),
                "display_name": profile.get("display_name"),
                "groups": assigned,
                "effective_permissions": effective,
                "sync_status": "ok" if all(item.get("status") == "synced" for item in assigned.values()) else ("partial" if assigned else "none"),
            }
        )
    return {
        "available": luckperms_available(paths),
        "storage_available": paths["groups_dir"].is_dir(),
        "groups": groups,
        "profiles": profile_rows,
        "commands": command_registry(paths["data"]),
        "audit": read_audit(paths),
        "state": state,
    }

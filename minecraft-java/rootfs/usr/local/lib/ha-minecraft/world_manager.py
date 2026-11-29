#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - the add-on image installs python3-yaml
    yaml = None

try:
    import options_config
except ImportError:  # pragma: no cover
    options_config = None


IGNORED_ROOTS = {
    "backups",
    "cache",
    "config",
    "crash-reports",
    "libraries",
    "logs",
    "migration-conflicts",
    "mods",
    "plugins",
    "plugins-disabled",
    "security",
    "trash",
    "versions",
    "world-exports",
    "world-imports",
}
DIMENSION_NAMES = {"DIM-1", "DIM1", "dimensions"}
LEGACY_SLOTS = ("WORLD_1", "WORLD_2", "WORLD_3")


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def slugify(value, fallback="world"):
    text = str(value or "").strip().lower()
    text = re.sub(r"[^a-z0-9_.-]+", "-", text).strip("-._")
    return text or fallback


def safe_folder_name(value):
    text = str(value or "").strip().replace("\\", "/").split("/")[-1]
    text = re.sub(r"[^A-Za-z0-9_. -]+", "-", text).strip(" .-")
    return text or "world"


def world_dir(data_dir, folder, writable=False):
    root = Path(data_dir).resolve()
    candidate = root / str(folder)
    path = candidate.resolve()
    if path == root or root not in path.parents:
        raise RuntimeError(f"World path is outside data directory: {folder}")
    if writable:
        for part in (candidate, *candidate.parents):
            if part == root:
                break
            if part.is_symlink():
                raise RuntimeError(f"World action refuses symlink: {part.name}")
    return path


def acquire_operation_lock(data_dir):
    # Keep the lock outside media backups; a restore must not restore a lock.
    path = world_dir(os.environ.get("RUNTIME_DATA_DIR", "/data"),
                     ".ha-world-operation-lock", writable=True)
    try:
        path.mkdir()
    except FileExistsError:
        return False
    try:
        recover_trash_transaction(data_dir)
    except BaseException:
        path.rmdir()
        raise
    return True


def release_operation_lock(data_dir):
    world_dir(os.environ.get("RUNTIME_DATA_DIR", "/data"),
              ".ha-world-operation-lock", writable=True).rmdir()


def running_world(data_dir):
    """Controller-owned identity, independent of editable options/UI state.

    On upgrade, protect the last level-name from server.properties until the
    controller has written its own marker. An uncertain state fails closed.
    """
    marker = world_dir(data_dir, ".runtime-world.json")
    if marker.exists():
        data = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise RuntimeError("Laufzeitwelt konnte nicht ermittelt werden")
        return data
    state_file = Path(os.environ.get("MINECRAFT_CONTROL_STATE_FILE", "/tmp/ha-minecraft-control-state"))
    state = state_file.read_text(encoding="utf-8").strip() if state_file.exists() else ""
    if state == "stopped":
        return {}
    for root in (Path(data_dir), Path(os.environ.get("RUNTIME_DATA_DIR", "/data"))):
        properties = root / "server.properties"
        if properties.is_file():
            for line in properties.read_text(encoding="utf-8").splitlines():
                if line.startswith("level-name="):
                    folder = line.split("=", 1)[1].strip()
                    if folder:
                        # Type unknown: refuse a live export until controller start.
                        return {"folder": folder, "server_type": "unknown"}
    if state in {"starting", "running", "stopping", "error"}:
        raise RuntimeError("Laufzeitwelt unbekannt; Welt-Aktion abgelehnt")
    return {}


def world_parts(data_dir, folder):
    return [world_dir(data_dir, folder + suffix, writable=True)
            for suffix in ("", "_nether", "_the_end")]


def part_names(folder):
    return {str(folder).casefold() + suffix for suffix in ("", "_nether", "_the_end")}


def reserve_activation(identifier):
    # Caller holds the world lock. Keep each request protected independently of
    # the singleton UI pending slot until its controller command is published.
    root = Path(os.environ.get("RUNTIME_DATA_DIR", "/data"))
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root,
                                     prefix=".ha-world-activation-", suffix=".json",
                                     delete=False) as handle:
        json.dump({"slot": identifier}, handle)
        handle.flush()
        os.fsync(handle.fileno())
        return Path(handle.name)


def protected_worlds(options, data_dir):
    worlds = reconcile_options(dict(options), data_dir)["options"]["worlds"]
    active_id = options.get("active_world")
    protected = [(entry["folder"], "Active world") for entry in worlds
                 if entry["id"] == active_id]
    if not protected:
        protected.append((legacy_active_folder(options), "Active world"))
    live = running_world(data_dir).get("folder")
    if live:
        protected.append((live, "Laufende Welt"))
    pending = Path(os.environ.get("MINECRAFT_PENDING_SLOT_FILE", "/tmp/ha-minecraft-pending-slot"))
    targets = [pending.read_text(encoding="utf-8").strip()] if pending.exists() else []
    root = Path(os.environ.get("RUNTIME_DATA_DIR", "/data"))
    for path in root.glob(".ha-world-activation-*.json"):
        try:
            target = json.loads(path.read_text(encoding="utf-8"))["slot"]
            if not isinstance(target, str) or not target:
                raise ValueError("Weltziel fehlt")
            targets.append(target)
        except FileNotFoundError:  # Publication finished while we read reservations.
            continue
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"Aktivierungsreservierung pruefen: {path}: {exc}") from exc
    queue = Path(os.environ.get("MINECRAFT_COMMAND_DIR", "/tmp/ha-minecraft-commands"))
    for path in queue.glob("*.json"):
        try:
            command = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:  # Controller consumed it while holding the world lock.
            continue
        if command.get("action") in {"world.activate", "world_slot"}:
            targets.append(str(command.get("slot") or ""))
    for target in filter(None, targets):
        entry = next((entry for entry in worlds if target == entry["id"]
                      or target.casefold() == entry["folder"].casefold()
                      or target.upper() == entry.get("legacy_slot")), None)
        protected.append((entry["folder"] if entry else target, "Vorgemerkte Welt"))
    return protected


def trash_journal():
    return world_dir(os.environ.get("RUNTIME_DATA_DIR", "/data"),
                     ".ha-world-trash-journal.json", writable=True)


def assert_no_trash_transaction():
    if trash_journal().exists():
        raise RuntimeError(f"Offene Papierkorb-Transaktion: {trash_journal()}; "
                           "Wiederherstellung unter der Weltsperre erforderlich")


def write_trash_journal(data):
    journal = trash_journal()
    temporary = journal.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, journal)
    # Persist the directory entry too on the Linux add-on filesystem.
    if os.name == "posix":
        descriptor = os.open(journal.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def recover_trash_transaction(data_dir):
    """Called only under the world lock; rollback every unfinished move plan.

    The complete plan precedes the first rename, so even a process death between
    a move and the next Python instruction is recoverable. Never overwrite data.
    """
    journal = trash_journal()
    if not journal.exists():
        return
    destination = "unbekannt (siehe Journal)"
    try:
        data = json.loads(journal.read_text(encoding="utf-8"))
        if (data.get("state") not in {"moving", "complete"}
                or data.get("folder") != safe_folder_name(data.get("folder"))):
            raise RuntimeError("Ungueltiges Papierkorbjournal")
        destination = world_dir(data_dir, data["destination"], writable=True)
        if destination.parent != world_dir(data_dir, "trash/worlds", writable=True):
            raise RuntimeError("Ungueltiges Papierkorbziel")
        if data.get("state") != "complete":
            runtime = Path(os.environ.get("RUNTIME_DATA_DIR", "/data")).resolve()
            for move in reversed(data["moves"]):
                kind, name = move["kind"], move["name"]
                if kind not in {"media", "runtime"} or name not in {
                        data["folder"] + suffix for suffix in ("", "_nether", "_the_end")}:
                    raise RuntimeError("Ungueltiger Verschiebeplan")
                # Preserve runtime Paper aliases without resolving their targets.
                source = (Path(data_dir).resolve() if kind == "media" else runtime) / name
                target = destination / kind / name
                source_exists = source.exists() or source.is_symlink()
                target_exists = target.exists() or target.is_symlink()
                if source_exists and target_exists:
                    raise RuntimeError(f"Quelle und Papierkorbziel belegt: {source}")
                if not source_exists and not target_exists:
                    raise RuntimeError(f"Weltteil fehlt: {source}")
                if target_exists:
                    shutil.move(str(target), str(source))
            if not data["had_tombstone"]:
                world_dir(data_dir, f".deleted-worlds/{data['folder']}", writable=True).unlink(missing_ok=True)
        journal.unlink()
    except Exception as exc:
        raise RuntimeError(f"Papierkorb-Wiederherstellung fehlgeschlagen; Daten unter {destination}; "
                           f"Journal {journal}: {exc}") from exc


def has_level_dat(path):
    return (Path(path) / "level.dat").is_file()


def dir_size_bytes(path):
    root = Path(path)
    if not root.is_dir():
        return 0
    total = 0
    for item in root.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def direct_world_folders(data_dir):
    root = Path(data_dir).resolve()
    worlds = []
    if not root.is_dir():
        return worlds
    for child in root.iterdir():
        if not child.is_dir() or child.is_symlink():
            continue
        name = child.name
        if name in IGNORED_ROOTS or name in DIMENSION_NAMES:
            continue
        if name.endswith("_nether") or name.endswith("_the_end"):
            continue
        if has_level_dat(child):
            worlds.append(child)
    return sorted(worlds, key=lambda item: item.name.lower())


def legacy_active_folder(options):
    slot = str(options.get("world_slot") or "CUSTOM").upper()
    if slot == "WORLD_1":
        return str(options.get("world_1_name") or options.get("level_name") or "world")
    if slot == "WORLD_2":
        return str(options.get("world_2_name") or options.get("level_name") or "world")
    if slot == "WORLD_3":
        return str(options.get("world_3_name") or options.get("level_name") or "world")
    return str(options.get("level_name") or "world")


def legacy_entries(options):
    entries = []
    custom_folder = str(options.get("level_name") or "").strip()
    if custom_folder:
        entries.append(
            {
                "id": slugify(custom_folder),
                "folder": custom_folder,
                "display_name": str(options.get("server_name") or custom_folder),
                "owner": str(options.get("server_owner") or ""),
                "enabled": True,
                "archived": False,
                "source": "legacy",
            }
        )
    for index, slot in enumerate(LEGACY_SLOTS, start=1):
        folder = str(options.get(f"world_{index}_name") or "").strip()
        if not folder:
            continue
        entries.append(
            {
                "id": slugify(folder),
                "folder": folder,
                "display_name": str(options.get(f"world_{index}_server_name") or folder),
                "owner": str(options.get(f"world_{index}_owner") or ""),
                "enabled": True,
                "archived": False,
                "source": "legacy",
                "legacy_slot": slot,
            }
        )
    return dedupe_entries(entries)


def normalize_entry(entry, data_dir):
    item = dict(entry or {})
    folder = safe_folder_name(item.get("folder") or item.get("display_name") or item.get("id") or "world")
    item["folder"] = folder
    item["id"] = slugify(item.get("id") or folder)
    item["display_name"] = str(item.get("display_name") or folder).strip() or folder
    item["owner"] = str(item.get("owner") or "").strip()
    item["enabled"] = bool(item.get("enabled", True))
    item["archived"] = bool(item.get("archived", False))
    item["missing"] = not has_level_dat(world_dir(data_dir, folder))
    item.setdefault("notes", "")
    return item


def dedupe_entries(entries):
    result = []
    seen_ids = set()
    seen_folders = set()
    for entry in entries:
        normalized_id = slugify(entry.get("id") or entry.get("folder"))
        folder_key = str(entry.get("folder") or "").lower()
        if not normalized_id or folder_key in seen_folders:
            continue
        base_id = normalized_id
        counter = 2
        while normalized_id in seen_ids:
            normalized_id = f"{base_id}-{counter}"
            counter += 1
        item = dict(entry)
        item["id"] = normalized_id
        seen_ids.add(normalized_id)
        seen_folders.add(folder_key)
        result.append(item)
    return result


def reconcile_options(options, data_dir):
    assert_no_trash_transaction()
    original = json.loads(json.dumps(options or {}, ensure_ascii=False))
    worlds = options.get("worlds")
    dynamic_existed = isinstance(worlds, list) and bool(worlds)
    entries = [normalize_entry(item, data_dir) for item in worlds] if isinstance(worlds, list) else []
    if not entries:
        entries = [normalize_entry(item, data_dir) for item in legacy_entries(options)]
    by_folder = {entry["folder"].lower(): entry for entry in entries}
    for folder_path in direct_world_folders(data_dir):
        key = folder_path.name.lower()
        if key in by_folder:
            by_folder[key]["missing"] = False
            continue
        item = normalize_entry(
            {
                "id": slugify(folder_path.name),
                "folder": folder_path.name,
                "display_name": folder_path.name,
                "owner": "",
                "enabled": True,
                "archived": False,
                "source": "filesystem",
            },
            data_dir,
        )
        entries.append(item)
        by_folder[key] = item
    entries = dedupe_entries(entries)
    by_id = {entry["id"]: entry for entry in entries}
    legacy_folder = legacy_active_folder(options)
    active = str(options.get("active_world") or "").strip()
    if not active:
        for entry in entries:
            if entry["folder"].lower() == legacy_folder.lower():
                active = entry["id"]
                break
        if not active:
            active = slugify(legacy_folder)
    if active not in by_id:
        candidates = [entry for entry in entries if entry.get("enabled") and not entry.get("archived") and not entry.get("missing")]
        active = candidates[0]["id"] if candidates else (entries[0]["id"] if entries else slugify(legacy_folder))
    options["worlds"] = entries
    options["active_world"] = active
    active_entry = by_id.get(active) or (entries[0] if entries else normalize_entry({"folder": legacy_folder}, data_dir))
    options["level_name"] = active_entry["folder"]
    return {
        "options": options,
        "changed": original != options,
        "migrated": not dynamic_existed,
        "world_count": len(entries),
        "active_world": active,
    }


def resolve(options, data_dir):
    data = reconcile_options(dict(options or {}), data_dir)["options"]
    worlds = data.get("worlds") if isinstance(data.get("worlds"), list) else []
    active_id = str(data.get("active_world") or "").strip()
    active = next((entry for entry in worlds if entry.get("id") == active_id), None)
    source = "dynamic" if worlds else "legacy"
    if not active:
        active = normalize_entry({"folder": legacy_active_folder(data)}, data_dir)
        source = "legacy"
    active = normalize_entry(active, data_dir)
    path = world_parts(data_dir, active["folder"])[0]
    return {
        "id": active["id"],
        "folder": active["folder"],
        "path": str(path),
        "display_name": active["display_name"],
        "owner": active.get("owner", ""),
        "enabled": active.get("enabled", True),
        "archived": active.get("archived", False),
        "missing": active.get("missing", False),
        "source": source,
        "worlds": worlds,
    }


def world_status(entry, data_dir, active_id=""):
    entry = normalize_entry(entry, data_dir)
    path = world_dir(data_dir, entry["folder"])
    if entry["id"] == active_id:
        status = "Aktiv"
    elif entry.get("archived"):
        status = "Archiviert"
    elif entry.get("missing"):
        status = "Missing"
    elif not has_level_dat(path):
        status = "Fehlerhaft"
    else:
        status = "Verfuegbar"
    return status


def world_health(entry, data_dir, active_id="", include_size=False):
    entry = normalize_entry(entry, data_dir)
    path = world_dir(data_dir, entry["folder"])
    level_dat = path / "level.dat"
    player_dirs = [path / "playerdata", path / "players", path / "stats", path / "players" / "stats"]
    player_count = len({file.stem for root in player_dirs if root.is_dir() for file in root.glob("*.json")})
    size_bytes = int(entry.get("size_bytes") or 0)
    if include_size:
        size_bytes = dir_size_bytes(path)
    info = {
        **entry,
        "path": str(path),
        "status": world_status(entry, data_dir, active_id),
        "level_dat": level_dat.is_file(),
        "writable": os.access(path, os.W_OK) if path.exists() else os.access(path.parent, os.W_OK),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / 1024 / 1024, 1),
        "nether": (path / "DIM-1").is_dir() or (path.parent / f"{entry['folder']}_nether").is_dir(),
        "end": (path / "DIM1").is_dir() or (path.parent / f"{entry['folder']}_the_end").is_dir(),
        "session_lock": (path / "session.lock").is_file(),
        "player_count": player_count,
        "last_started": entry.get("last_started", ""),
        "last_backup": entry.get("last_backup", ""),
        "minecraft_version": entry.get("minecraft_version", ""),
        "gamemode": entry.get("gamemode", ""),
        "difficulty": entry.get("difficulty", ""),
        "data_version": entry.get("data_version", ""),
    }
    return info


def list_world_health(options, data_dir, include_size=False):
    resolved = resolve(options, data_dir)
    return [world_health(entry, data_dir, resolved.get("id", ""), include_size) for entry in resolved.get("worlds", [])]


def read_options(path):
    if options_config is not None:
        return options_config.read_yaml(path)
    if yaml is None:
        return {}
    source = Path(path)
    if not source.is_file():
        return {}
    data = yaml.safe_load(source.read_text(encoding="utf-8-sig")) or {}
    return data if isinstance(data, dict) else {}


def write_options(path, data):
    if options_config is not None:
        options_config.write_yaml(path, data)
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(data, allow_unicode=True, default_flow_style=False, sort_keys=False), encoding="utf-8")


def update_options(path, data_dir, mutator):
    source = Path(path)
    options = read_options(source)
    reconciled = reconcile_options(options, data_dir)["options"]
    result = mutator(reconciled)
    reconciled = reconcile_options(reconciled, data_dir)["options"]
    write_options(source, reconciled)
    return result if result is not None else {"ok": True}


def find_world(options, data_dir, identifier):
    needle = str(identifier or "").strip()
    if not needle:
        return None
    resolved = resolve(options, data_dir)
    for entry in resolved.get("worlds", []):
        if needle == entry.get("id") or needle.lower() == str(entry.get("folder") or "").lower():
            return entry
        if needle.upper() == str(entry.get("legacy_slot") or ""):
            return entry
    if needle.upper() == "CUSTOM":
        folder = legacy_active_folder(options)
        for entry in resolved.get("worlds", []):
            if folder.lower() == str(entry.get("folder") or "").lower():
                return entry
    return None


def activate_world(options, data_dir, identifier):
    entry = find_world(options, data_dir, identifier)
    if not entry:
        raise RuntimeError(f"Unknown world: {identifier}")
    entry = normalize_entry(entry, data_dir)
    world_parts(data_dir, entry["folder"])
    if entry.get("archived"):
        raise RuntimeError(f"World {entry['display_name']} is archived")
    if entry.get("missing"):
        path = world_dir(data_dir, entry["folder"])
        allow_create = bool(options.get("allow_create_worlds", True))
        if not allow_create:
            raise RuntimeError(f"World folder {entry['folder']} is missing")
        if path.exists() and any(path.iterdir()):
            raise RuntimeError(f"World folder {entry['folder']} exists but has no level.dat")
    options["active_world"] = entry["id"]
    options["level_name"] = entry["folder"]
    for world in options.get("worlds") or []:
        if world.get("id") == entry["id"]:
            world["last_started"] = now_iso()
    return {"ok": True, "active_world": entry["id"], "folder": entry["folder"]}


def create_world(options, data_dir, folder, display_name="", owner="", activate=False):
    assert_no_trash_transaction()
    folder = safe_folder_name(folder or display_name)
    new_id = slugify(folder)
    worlds = options.setdefault("worlds", [])
    for entry in reconcile_options(dict(options), data_dir)["options"]["worlds"]:
        if folder.casefold() != entry["folder"].casefold() and part_names(folder) & part_names(entry["folder"]):
            raise RuntimeError(f"World dimensions collide: {folder} / {entry['folder']}")
    if find_world(options, data_dir, new_id) or find_world(options, data_dir, folder):
        raise RuntimeError(f"World already exists: {folder}")
    path = world_parts(data_dir, folder)[0]
    if path.exists() and any(path.iterdir()) and not has_level_dat(path):
        raise RuntimeError(f"Folder exists but is not a Minecraft world: {folder}")
    entry = normalize_entry(
        {
            "id": new_id,
            "folder": folder,
            "display_name": display_name or folder,
            "owner": owner,
            "enabled": True,
            "archived": False,
            "created_at": now_iso(),
        },
        data_dir,
    )
    worlds.append(entry)
    # Activation is a controller request, never an option change at registration.
    return {"ok": True, "world": entry}


def set_archived(options, data_dir, identifier, archived):
    entry = find_world(options, data_dir, identifier)
    if not entry:
        raise RuntimeError(f"Unknown world: {identifier}")
    if archived and entry.get("id") == options.get("active_world"):
        raise RuntimeError("Active world cannot be archived")
    for world in options.get("worlds") or []:
        if world.get("id") == entry.get("id"):
            world["archived"] = bool(archived)
            world["enabled"] = not bool(archived)
            world["updated_at"] = now_iso()
            return {"ok": True, "world": normalize_entry(world, data_dir)}
    raise RuntimeError(f"Unknown world: {identifier}")


def update_world(options, data_dir, identifier, display_name=None, owner=None, notes=None):
    entry = find_world(options, data_dir, identifier)
    if not entry:
        raise RuntimeError(f"Unknown world: {identifier}")
    for world in options.get("worlds") or []:
        if world.get("id") == entry.get("id"):
            if display_name is not None:
                world["display_name"] = str(display_name).strip() or world.get("display_name") or world.get("folder")
            if owner is not None:
                world["owner"] = str(owner).strip()
            if notes is not None:
                world["notes"] = str(notes).strip()
            world["updated_at"] = now_iso()
            return {"ok": True, "world": normalize_entry(world, data_dir)}
    raise RuntimeError(f"Unknown world: {identifier}")


def delete_to_trash(options, data_dir, identifier):
    entry = find_world(options, data_dir, identifier)
    if not entry:
        raise RuntimeError(f"Unknown world: {identifier}")
    folder = entry["folder"]
    for protected, reason in protected_worlds(options, data_dir):
        if part_names(folder) & part_names(protected):
            raise RuntimeError(f"{reason}: Weltteile duerfen nicht geloescht werden ({protected})")
    media = world_parts(data_dir, folder)
    runtime_root = Path(os.environ.get("RUNTIME_DATA_DIR", "/data"))
    runtime = []
    for source in media:
        candidate = runtime_root.resolve() / source.name
        if candidate.is_symlink() and candidate.resolve() == source:
            # Paper's controller-created /data alias: move the link itself,
            # never traverse it. All other world symlinks remain forbidden.
            runtime.append(candidate)
        else:
            runtime.append(world_dir(runtime_root, source.name, writable=True))
    trash_root = world_dir(data_dir, "trash/worlds", writable=True)
    trash_root.mkdir(parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix=f"{folder}-", dir=trash_root))
    tombstone = world_dir(data_dir, f".deleted-worlds/{folder}", writable=True)
    tombstone.parent.mkdir(exist_ok=True)
    seen = set()
    moves = []
    for kind, paths in (("media", media), ("runtime", runtime)):
        for path in paths:
            if path in seen or not (path.exists() or path.is_symlink()):
                continue
            seen.add(path)
            moves.append({"kind": kind, "name": path.name})
    journal = {"state": "moving", "folder": folder,
               "destination": destination.relative_to(Path(data_dir).resolve()).as_posix(),
               "had_tombstone": tombstone.exists(), "moves": moves}
    write_trash_journal(journal)
    try:
        tombstone.write_text(now_iso(), encoding="utf-8")
        for move in moves:
            root = Path(data_dir).resolve() if move["kind"] == "media" else runtime_root.resolve()
            path = root / move["name"]
            target = destination / move["kind"] / move["name"]
            target.parent.mkdir(exist_ok=True)
            shutil.move(str(path), str(target))
        journal["state"] = "complete"
        write_trash_journal(journal)
    except Exception:
        recover_trash_transaction(data_dir)
        raise
    trash_journal().unlink()
    options["worlds"] = [world for world in options.get("worlds") or [] if world.get("id") != entry.get("id")]
    return {"ok": True, "deleted": entry["id"]}


def export_world(options, data_dir, identifier, rcon=None):
    # Same mkdir lock as backup.sh (also covers restore). Never break stale locks.
    # Lock order is world -> backup; backup never requests the world lock.
    backup_dir = Path(os.environ.get("BACKUP_DIR", str(Path(data_dir) / "backups")))
    backup_dir.mkdir(parents=True, exist_ok=True)
    lock = backup_dir / ".operation-lock"
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise RuntimeError(f"Backup/Restore/Export aktiv oder verwaiste Sperre pruefen: {lock}") from exc
    try:
        return export_world_locked(options, data_dir, identifier, rcon)
    finally:
        lock.rmdir()


def export_world_locked(options, data_dir, identifier, rcon=None):
    entry = find_world(options, data_dir, identifier)
    if not entry:
        raise RuntimeError(f"Unknown world: {identifier}")
    folder = entry["folder"]
    paths = world_parts(data_dir, folder)
    live = running_world(data_dir)
    exporting_live = live.get("folder", "").casefold() == folder.casefold()
    if exporting_live:
        if rcon is None:
            raise RuntimeError("Export der laufenden Welt erfordert verfuegbares RCON")
        if live.get("server_type") == "unknown":
            raise RuntimeError("Laufzeitwelt nicht eindeutig; Server vor Export neu starten")
        if live.get("server_type") == "VANILLA":
            paths = world_parts(os.environ.get("RUNTIME_DATA_DIR", "/data"), folder)
    if not has_level_dat(paths[0]):
        raise RuntimeError(f"World folder is not valid: {entry['folder']}")
    export_dir = world_dir(data_dir, "world-exports", writable=True)
    export_dir.mkdir(parents=True, exist_ok=True)
    target = world_dir(data_dir, f"world-exports/{folder}-{time.time_ns()}.tar.gz", writable=True)
    tmp = None
    try:
        try:
            if exporting_live:
                rcon(options, "save-off")
                rcon(options, "save-all flush")
            with tempfile.NamedTemporaryFile(prefix=".world-export-", suffix=".tmp",
                                             dir=export_dir, delete=False) as handle:
                tmp = Path(handle.name)
            with tarfile.open(tmp, "w:gz") as archive:
                for path in paths:
                    if path.exists():
                        archive.add(path, arcname=path.name)
        finally:
            if exporting_live:
                rcon(options, "save-on")
        os.replace(tmp, target)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()
    return {"ok": True, "path": str(target)}


def import_archive(options, data_dir, archive_path, display_name="", owner="", activate=False):
    assert_no_trash_transaction()
    archive = Path(archive_path).resolve()
    if not archive.is_file():
        raise RuntimeError(f"Archive not found: {archive}")
    tmp_root = Path(data_dir) / "world-imports" / f"import-{int(time.time())}-{os.getpid()}"
    tmp_root.mkdir(parents=True, exist_ok=True)
    try:
        if archive.suffix.lower() == ".zip":
            with zipfile.ZipFile(archive) as zf:
                for member in zf.infolist():
                    target = (tmp_root / member.filename).resolve()
                    if tmp_root.resolve() not in target.parents and target != tmp_root.resolve():
                        raise RuntimeError("Import archive contains unsafe paths")
                zf.extractall(tmp_root)
        elif archive.name.lower().endswith((".tar.gz", ".tgz")):
            with tarfile.open(archive, "r:gz") as tf:
                for member in tf.getmembers():
                    target = (tmp_root / member.name).resolve()
                    if tmp_root.resolve() not in target.parents and target != tmp_root.resolve():
                        raise RuntimeError("Import archive contains unsafe paths")
                tf.extractall(tmp_root)
        else:
            raise RuntimeError("Supported imports: zip, tar.gz, tgz")
        candidates = [path for path in tmp_root.iterdir() if path.is_dir() and has_level_dat(path)]
        if has_level_dat(tmp_root):
            candidates.insert(0, tmp_root)
        if not candidates:
            raise RuntimeError("Import archive does not contain a top-level Minecraft world")
        source = candidates[0]
        folder = safe_folder_name(display_name or source.name)
        destination = world_dir(data_dir, folder)
        counter = 2
        while destination.exists():
            folder = safe_folder_name(f"{source.name}-{counter}")
            destination = world_dir(data_dir, folder)
            counter += 1
        shutil.move(str(source), str(destination))
        return create_world(options, data_dir, folder, display_name or folder, owner, activate)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["reconcile", "resolve", "activate", "check-activate", "list", "health", "recover"])
    parser.add_argument("--options-file", required=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--world", default="")
    args = parser.parse_args()

    owned = os.environ.get("HA_WORLD_OPERATION_LOCK_HELD") != "1"
    if owned and not acquire_operation_lock(args.data_dir):
        raise RuntimeError(f"Welt-Aktion aktiv oder verwaiste Weltsperre pruefen; Journal: {trash_journal()}")
    try:
        if not owned:
            recover_trash_transaction(args.data_dir)
        run_action(args)
    finally:
        if owned:
            release_operation_lock(args.data_dir)


def run_action(args):
    if args.action == "recover":
        return
    options = read_options(args.options_file)
    if args.action == "reconcile":
        result = reconcile_options(options, args.data_dir)
        if result["changed"]:
            write_options(args.options_file, result["options"])
        print(json.dumps({key: value for key, value in result.items() if key != "options"}, ensure_ascii=False))
    elif args.action == "resolve":
        print(json.dumps(resolve(options, args.data_dir), ensure_ascii=False))
    elif args.action == "list":
        reconciled = reconcile_options(options, args.data_dir)["options"]
        print(json.dumps(list_world_health(reconciled, args.data_dir, include_size=True), ensure_ascii=False))
    elif args.action == "health":
        entry = find_world(options, args.data_dir, args.world) if args.world else resolve(options, args.data_dir)
        print(json.dumps(world_health(entry, args.data_dir, include_size=True), ensure_ascii=False))
    elif args.action == "check-activate":
        print(json.dumps(activate_world(options, args.data_dir, args.world), ensure_ascii=False))
    elif args.action == "activate":
        def mutator(data):
            return activate_world(data, args.data_dir, args.world)
        print(json.dumps(update_options(args.options_file, args.data_dir, mutator), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

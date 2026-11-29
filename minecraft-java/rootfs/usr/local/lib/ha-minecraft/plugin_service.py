"""One queue for plugin bytes and user intent; activation only before server start.

Local uploads are hashed at receipt (integrity, not publisher authentication).
Remote sources must supply SHA-512. Identity always comes from the descriptor.
"""
import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zipfile

import yaml

_lock = threading.RLock()


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write((json.dumps(value, indent=2) + "\n").encode())
    os.replace(handle.name, path)


def read_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def locked(root):
    state = Path(root) / "plugin-service"
    state.mkdir(parents=True, exist_ok=True)
    with _lock, (state / "lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.seek(0, 2) == 0:
                handle.write(b"0")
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
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield state
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def descriptor(content):
    with zipfile.ZipFile(io.BytesIO(content)) as jar:
        for name in ("paper-plugin.yml", "plugin.yml"):
            if name not in jar.namelist():
                continue
            if jar.getinfo(name).file_size > 512 * 1024:
                raise ValueError("Plugin descriptor too large")
            data = yaml.safe_load(jar.read(name))
            plugin = data.get("name") if isinstance(data, dict) else None
            if not isinstance(plugin, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", plugin) or plugin in {".", ".."}:
                raise ValueError("Invalid plugin identity")
            return {"id": plugin.lower(), "name": plugin, "version": str(data.get("version", ""))}
    raise ValueError("Missing plugin.yml/paper-plugin.yml")


def identity(path):
    try:
        return descriptor(Path(path).read_bytes())["id"]
    except (OSError, ValueError, zipfile.BadZipFile, yaml.YAMLError):
        return ""


def digest(content):
    return hashlib.sha512(content).hexdigest()


def verify(content, expected):
    if not re.fullmatch(r"[0-9a-fA-F]{128}", str(expected or "")):
        raise ValueError("Missing or invalid SHA-512")
    if digest(content) != expected.lower():
        raise ValueError("SHA-512 mismatch")
    return descriptor(content)


def inventory(root, plugin_id):
    root = Path(root)
    return [p for p in sorted((root / "plugins").glob("*.jar")) if identity(p) == plugin_id]


def status(root, plugin_id):
    with locked(root) as state:
        records = read_json(state / "registry.json", {})
        pending = read_json(state / "pending.json", {})
        record = records.get(plugin_id, {}).copy()
        active = inventory(root, plugin_id)
        if not record and active:
            content = active[0].read_bytes()
            record = {**descriptor(content), "sha512": digest(content), "source": "legacy-local",
                      "managed": False, "enabled": True}
        record["pending"] = pending.get(plugin_id)
        if not records.get(plugin_id) and not active and not record["pending"]:
            # Legacy browser disables have no registry; treat them as user intent.
            record["user_disabled"] = any(identity(path) == plugin_id for path in (Path(root) / "plugins-disabled").glob("*.jar"))
        record["user_disabled"] = bool(record.get("user_disabled") or
                                        (record["pending"] or {}).get("user_disabled"))
        return record


def stage(root, content, expected_sha512, source, *, managed=False, explicit=False, expected_id=None, initial_config=None):
    meta = verify(content, expected_sha512)
    plugin_id = meta["id"]
    if expected_id and plugin_id != expected_id:
        raise ValueError("Downloaded plugin identity differs from expected identity")
    with locked(root) as state:
        registry = read_json(state / "registry.json", {})
        pending = read_json(state / "pending.json", {})
        current = registry.get(plugin_id, {})
        legacy_disabled = not current and not inventory(root, plugin_id) and any(identity(p) == plugin_id for p in (Path(root) / "plugins-disabled").glob("*.jar"))
        if (legacy_disabled or current.get("user_disabled") or pending.get(plugin_id, {}).get("user_disabled")) and not explicit:
            raise ValueError("Plugin vom Nutzer deaktiviert")
        active = inventory(root, plugin_id)
        if pending.get(plugin_id) and not explicit:
            return pending[plugin_id]
        if plugin_id == "grimac" and managed and not explicit and not active:
            raise ValueError("Grim requires an explicit verified installation request")
        if active and not explicit:
            return {**meta, "unchanged": True}
        # Freeze bytes, provenance and digest together. Startup revalidates all three.
        staged = state / (uuid.uuid4().hex + ".jar")
        staged.write_bytes(content)
        pending[plugin_id] = {**meta, "action": "install", "file": staged.name,
                              "sha512": expected_sha512.lower(), "source": source,
                              "managed": managed, "user_disabled": False, "initial_config": initial_config or {}}
        atomic_json(state / "pending.json", pending)
        return pending[plugin_id]


def disable(root, plugin_id, *, user=True):
    with locked(root) as state:
        pending = read_json(state / "pending.json", {})
        registry = read_json(state / "registry.json", {})
        user = user or registry.get(plugin_id, {}).get("user_disabled", False) or pending.get(plugin_id, {}).get("user_disabled", False)
        pending[plugin_id] = {"id": plugin_id, "action": "disable", "user_disabled": user}
        atomic_json(state / "pending.json", pending)
    return Path(root) / "plugins-disabled"


def restore(root, plugin_id, *, explicit=False):
    record = status(root, plugin_id)
    if record.get("user_disabled") and not explicit:
        return False
    candidates = inventory(root, plugin_id) if explicit else []
    candidates += list((Path(root) / "plugins-disabled").glob("*.jar"))
    candidates += list((Path(root) / "plugins").glob("*.jar.disabled"))
    mismatched = False
    for path in candidates:
        if not explicit and not record.get("sha512") and path.parent.name == "plugins-disabled":
            continue
        if identity(path) == plugin_id:
            content = path.read_bytes()
            expected = record.get("sha512") or digest(content)
            if digest(content) != expected:
                mismatched = True
                continue
            stage(root, content, expected, record.get("source", "legacy-local"),
                  managed=record.get("managed", False), explicit=explicit, expected_id=plugin_id)
            return True
    if mismatched:
        raise ValueError("No disabled plugin matches recorded SHA-512")
    return False


def _restore_snapshot(root, state, journal):
    plugins = Path(root) / "plugins"
    snapshot = state / journal["snapshot"]
    target = plugins / journal["target"]
    if journal.get("new_installed") and target.exists():
        target.replace(snapshot / "failed.jar")
    for name in journal["jars"]:
        original = snapshot / "jars" / name
        if original.exists():
            shutil.copy2(original, plugins / name)
    config = plugins / journal["config"]
    saved = snapshot / "config"
    if not saved.exists() and config.exists() and journal.get("config_created"):
        config.replace(snapshot / ("failed-config-" + uuid.uuid4().hex))
    if saved.exists():
        if config.exists():
            config.replace(snapshot / ("failed-config-" + uuid.uuid4().hex))
        shutil.copytree(saved, config)
    atomic_json(state / "registry.json", journal["registry_before"])
    # An interrupted start can leave the browser available before the next start.
    # Restore consumed requests, but retain newer uploads/disables queued since
    # the journal was written. Only controlled startup changes active files.
    pending = {**journal["pending_before"], **read_json(state / "pending.json", {})}
    atomic_json(state / "pending.json", pending)


def apply_pending(root, *, controlled_start=False):
    if not controlled_start:
        raise ValueError("Plugin activation requires controlled server start")
    root = Path(root)
    plugins = root / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    with locked(root) as state:
        journal_path = state / "transaction.json"
        journal = read_json(journal_path, {})
        if journal:
            _restore_snapshot(root, state, journal)
            atomic_json(journal_path, {})
        registry = read_json(state / "registry.json", {})
        pending = read_json(state / "pending.json", {})
        for plugin_id, request in list(pending.items()):
            active = inventory(root, plugin_id)
            meta = registry.get(plugin_id, {}).copy()
            if active and not meta:
                content_before = active[0].read_bytes()
                meta = {**descriptor(content_before), "sha512": digest(content_before), "source": "legacy-local", "managed": False}
            if request["action"] == "install":
                content = (state / request["file"]).read_bytes()
                verified = verify(content, request["sha512"])
                if verified["id"] != plugin_id:
                    raise ValueError("Staged plugin identity changed")
                meta.update(request)
            name = meta.get("name") or (descriptor(active[0].read_bytes())["name"] if active else plugin_id)
            target = plugins / (name + ".jar")
            if target.exists() and target not in active:
                raise ValueError("Plugin filename conflicts with another identity")
            snapshot = state / "rollback" / uuid.uuid4().hex
            (snapshot / "jars").mkdir(parents=True)
            for path in active:
                shutil.copy2(path, snapshot / "jars" / path.name)
            config = plugins / name
            if config.exists():
                shutil.copytree(config, snapshot / "config")
            journal = {"snapshot": str(snapshot.relative_to(state)), "jars": [p.name for p in active],
                       "target": target.name, "config": name, "new_installed": request["action"] == "install",
                       "config_created": not config.exists(), "registry_before": registry, "pending_before": pending}
            atomic_json(journal_path, journal)
            journal = read_json(journal_path, {})
            try:
                disabled = root / "plugins-disabled"
                disabled.mkdir(exist_ok=True)
                for path in active:
                    path.replace(disabled / (uuid.uuid4().hex + "-" + path.name))
                if request["action"] == "install":
                    temp = plugins / ("." + uuid.uuid4().hex + ".tmp")
                    temp.write_bytes(content)
                    os.replace(temp, target)
                    for filename, text in request.get("initial_config", {}).items():
                        if Path(filename).name != filename or filename in {".", ".."}:
                            raise ValueError("Invalid initial config filename")
                        destination = config / filename
                        if not destination.exists():
                            config.mkdir(exist_ok=True)
                            destination.write_text(text, encoding="utf-8")
                meta.update(user_disabled=request.get("user_disabled", False),
                            enabled=request["action"] == "install", rollback=str(snapshot.relative_to(state)))
                registry[plugin_id] = meta
                atomic_json(state / "registry.json", registry)
                pending.pop(plugin_id)
                atomic_json(state / "pending.json", pending)
                atomic_json(journal_path, {})
            except Exception:
                _restore_snapshot(root, state, journal)
                atomic_json(journal_path, {})
                raise
    return registry


def remote_bytes(url):
    if urllib.parse.urlparse(url).scheme != "https":
        raise ValueError("Plugin downloads require HTTPS")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "HA-Minecraft"}), timeout=30) as response:
        content = response.read(128 * 1024 * 1024 + 1)
    if len(content) > 128 * 1024 * 1024:
        raise ValueError("Plugin download too large")
    return content


def resolve_modrinth(slug, version):
    if not version or version.upper() == "LATEST":
        raise ValueError("Concrete Minecraft version required for plugin compatibility")
    query = urllib.parse.urlencode({"loaders": json.dumps(["paper", "spigot", "bukkit"]),
                                    "game_versions": json.dumps([version])})
    releases = json.loads(remote_bytes("https://api.modrinth.com/v2/project/" + urllib.parse.quote(slug, safe="") + "/version?" + query))
    for release in releases:
        if version not in release.get("game_versions", []) or release.get("version_type") != "release":
            continue
        if not set(release.get("loaders", [])) & {"paper", "spigot", "bukkit"}:
            continue
        files = release.get("files", [])
        chosen = next((f for f in files if f.get("primary")), files[0] if files else None)
        if chosen and re.fullmatch(r"[0-9a-fA-F]{128}", chosen.get("hashes", {}).get("sha512", "")):
            return chosen["url"] + "#sha512=" + chosen["hashes"]["sha512"]
    raise ValueError("No compatible stable plugin with SHA-512")


def stage_remote(root, reference, version):
    if not reference.startswith("https://"):
        reference = resolve_modrinth(reference, version)
    url, fragment = urllib.parse.urldefrag(reference)
    expected = urllib.parse.parse_qs(fragment).get("sha512", [""])[0]
    if not re.fullmatch(r"[0-9a-fA-F]{128}", expected):
        raise ValueError("Remote plugin URL requires #sha512=<digest>")
    return stage(root, remote_bytes(url), expected, url, managed=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["resolve", "start"])
    parser.add_argument("--data-dir")
    parser.add_argument("--version", default="LATEST")
    parser.add_argument("--slug")
    args = parser.parse_args()
    if args.action == "resolve":
        print(resolve_modrinth(args.slug, args.version))
        return
    import sys
    for reference in sys.stdin.read().splitlines():
        if reference.strip():
            try:
                stage_remote(args.data_dir, reference.strip(), args.version)
            except Exception as exc:
                # Reject only this source, never fall back to an unchecked download.
                print(f"[plugins] Installation refused: {exc}", file=sys.stderr)
    apply_pending(args.data_dir, controlled_start=True)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Gepinnte Plugins (Geyser, Floodgate, PacketEvents): Datendatei, Override, Hashpruefung, atomarer Austausch.

Die eingebauten Pins stehen in plugin_pins.json (neben diesem Modul). Ein Bump aendert nur
den JSON-Eintrag. Der Owner kann ueber die Oberflaeche eine andere Version waehlen; die Wahl liegt
als Override im Datenverzeichnis (plugin_pins_override.json) und hat Vorrang. Es gibt bewusst
keinen "latest"-Abruf beim Installieren: installiert wird nur, was einen geprueften Hash hat.

Ablauf je Pin: passende Datei mit korrektem Hash vorhanden -> nichts laden;
sonst in temporaere Datei laden, Hash pruefen, atomar nach plugins/ verschieben
und erst danach veraltete Dateien derselben internen Plugin-Identitaet entfernen. Deaktivierte
Plugins bleiben in plugins-disabled/ bzw. als .jar.disabled deaktiviert. Fehler werden nur
geloggt (und im Status vermerkt), der Serverstart laeuft immer weiter.

Die Versionspruefung liest nur von den Quell-APIs (GeyserMC, Modrinth), nach Zeitplan oder per
Knopf, cached das Ergebnis in plugin_pins_check.json und schreibt hoechstens eine Logzeile.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
_service_spec = importlib.util.spec_from_file_location("pin_plugin_service", HERE / "plugin_service.py")
_service = importlib.util.module_from_spec(_service_spec)
_service_spec.loader.exec_module(_service)
PINS_FILE = HERE / "plugin_pins.json"
OVERRIDE_NAME = "plugin_pins_override.json"
SETTINGS_NAME = "plugin_pins_settings.json"
CHECK_NAME = "plugin_pins_check.json"
CHECK_SCHEMA = 2  # Recheck results produced by the old endpoint/version parser.
STATE_NAME = "plugin_pins_state.json"
BACKUP_DIR_NAME = "plugin-pin-backups"

ALLOWED_HOSTS = ("download.geysermc.org", "api.modrinth.com", "cdn.modrinth.com")
VERSION_RE = re.compile(r"\d+(?:\.\d+){1,3}")
BUILD_RE = re.compile(r"\d{1,9}")
MODRINTH_BUILD_RE = re.compile(r"modrinth:([A-Za-z0-9]{6,16})")
FILENAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.jar")
PACKETEVENTS_FILE_RE = re.compile(r"packetevents-spigot-\d+(?:\.\d+){1,3}\.jar")
MODRINTH_PROJECT = "HYKaKraK"
MODRINTH_LOADERS = {"paper", "spigot", "bukkit"}
FETCH_TIMEOUT = 10
MAX_VERSIONS = 30

# Feste Liste der Plugins. Aenderbar ueber Datei/Override sind nur die Felder von validate_entry.
# Bedingung: "bedrock" = bedrock_enabled aktiv, "grim" = Security und Grim aktiv.
META = {
    "geyser-spigot": {
        "name": "Geyser-Spigot", "label": "Geyser", "subtitle": "Bedrock-Brücke",
        "source": "geysermc", "project": "geyser", "filename": "Geyser-Spigot.jar", "hash_algorithm": "sha256",
        "old_patterns": (r"geyser(?:-spigot)?(?:[-_.+]v?\d.*)?\.jar",), "condition": "bedrock",
    },
    "floodgate": {
        "name": "Floodgate-Spigot", "label": "Floodgate", "subtitle": "Bedrock-Login",
        "source": "geysermc", "project": "floodgate", "filename": "floodgate-spigot.jar", "hash_algorithm": "sha256",
        "old_patterns": (r"floodgate(?:-spigot)?(?:[-_.+]v?\d.*)?\.jar",), "condition": "bedrock",
    },
    "packetevents": {
        "name": "PacketEvents", "label": "PacketEvents", "subtitle": "nur bei aktivem Grim",
        "source": "modrinth", "project": MODRINTH_PROJECT, "filename": None, "hash_algorithm": "sha512",
        "old_patterns": (r"packetevents(?:-spigot)?(?:[-_.+]v?\d.*)?\.jar",), "condition": "grim",
    },
}
ORDER = ("geyser-spigot", "floodgate", "packetevents")

DEFAULT_SETTINGS = {"check_interval": "daily", "auto_update": "off", "backup_before_update": True}
CHECK_INTERVALS = {"off": 0, "daily": 24 * 3600, "weekly": 7 * 24 * 3600}
AUTO_UPDATE_MODES = ("off", "patch")

ERR_HASH = "Prüfwert stimmt nicht, nichts installiert"
ERR_DOWNLOAD = "Download fehlgeschlagen, vorhandene Datei bleibt"
ERR_UNREACHABLE = "Quelle nicht erreichbar"
ERR_DNS = "DNS-Auflösung fehlgeschlagen"
ERR_TIMEOUT = "Zeitüberschreitung der Quelle"
ERR_TLS = "TLS-Verbindung fehlgeschlagen"
ERR_PARSE = "Antwort nicht lesbar (Parsefehler)"
ERR_OLDER = "Versionsliste älter als Pin"
ERR_UNUSABLE = "Antwort der Quelle unbrauchbar (kein gültiger Prüfwert)"
ERR_BACKUP = "Backup fehlgeschlagen, nichts installiert"


def log(message):
    print(f"[plugin-pins] {message}", flush=True)


# ---------------------------------------------------------------- Dateien

def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def atomic_write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(value, out, indent=2, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- Validierung

def validate_entry(pid, entry):
    """Prueft einen Pin-Eintrag streng und gibt die normalisierten Felder zurueck (sonst ValueError)."""
    meta = META.get(pid) if isinstance(pid, str) else None
    if meta is None:
        raise ValueError("unbekanntes Plugin")
    if not isinstance(entry, dict):
        raise ValueError("Eintrag ist kein Objekt")
    version = str(entry.get("version") or "")
    build = str(entry.get("build") or "")
    filename = str(entry.get("filename") or "")
    url = str(entry.get("url") or "")
    algorithm = str(entry.get("hash_algorithm") or "").lower()
    digest = str(entry.get("hash") or "").lower()
    if not VERSION_RE.fullmatch(version):
        raise ValueError("ungültige Version")
    if algorithm != meta["hash_algorithm"]:
        raise ValueError("falscher Hash-Algorithmus")
    if not re.fullmatch(r"[0-9a-f]{%d}" % (hashlib.new(algorithm).digest_size * 2), digest):
        raise ValueError("ungültiger Hash")
    if not FILENAME_RE.fullmatch(filename) or ".." in filename:
        raise ValueError("ungültiger Dateiname")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS or parsed.netloc != parsed.hostname \
            or parsed.query or parsed.fragment:
        raise ValueError("ungültige oder nicht erlaubte URL")
    if meta["source"] == "geysermc":
        if not BUILD_RE.fullmatch(build):
            raise ValueError("ungültige Build-Nummer")
        if filename != meta["filename"]:
            raise ValueError("Dateiname passt nicht zum Plugin")
        expected = (f"https://download.geysermc.org/v2/projects/{meta['project']}/versions/{version}"
                    f"/builds/{build}/downloads/spigot")
    else:
        match = MODRINTH_BUILD_RE.fullmatch(build)
        if not match or filename != f"packetevents-spigot-{version}.jar":
            raise ValueError("ungültige Modrinth-Angaben")
        expected = f"https://cdn.modrinth.com/data/{meta['project']}/versions/{match.group(1)}/{filename}"
    if url != expected:
        raise ValueError("URL passt nicht zu Version und Build")
    return {"version": version, "build": build, "url": url, "filename": filename,
            "hash_algorithm": algorithm, "hash": digest}


def _make_pin(pid, entry, source):
    meta = META[pid]
    pin = {"id": pid, "name": meta["name"], "old_patterns": meta["old_patterns"],
           "condition": meta["condition"], "source": source}
    pin.update(entry)
    return pin


def load_builtin_entries(path=PINS_FILE):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("plugin_pins.json ist kein Objekt")
    entries = {}
    for pid in ORDER:
        if pid not in data:
            raise ValueError(f"plugin_pins.json: Eintrag {pid} fehlt")
        entries[pid] = validate_entry(pid, data[pid])
    return entries


def load_builtin(path=PINS_FILE):
    entries = load_builtin_entries(path)
    return tuple(_make_pin(pid, entries[pid], "builtin") for pid in ORDER)


PINS = load_builtin()


def builtin_entry(pid):
    for pin in PINS:
        if pin["id"] == pid:
            return {key: pin[key] for key in ("version", "build", "url", "filename", "hash_algorithm", "hash")}
    raise ValueError("unbekanntes Plugin")


def load_override(data_dir, ignored=None):
    """Gueltige Override-Eintraege; ungueltige werden ignoriert (und in `ignored` gesammelt)."""
    raw = read_json(Path(data_dir) / OVERRIDE_NAME, {})
    result = {}
    if not isinstance(raw, dict):
        return result
    for pid in ORDER:
        if pid not in raw:
            continue
        try:
            result[pid] = validate_entry(pid, raw[pid])
        except ValueError:
            if ignored is not None:
                ignored.append(pid)
    return result


def effective_pins(data_dir, ignored=None):
    override = load_override(data_dir, ignored)
    return tuple(_make_pin(pin["id"], override[pin["id"]], "override") if pin["id"] in override else pin
                 for pin in PINS)


# ---------------------------------------------------------------- Einstellungen

def load_settings(data_dir):
    raw = read_json(Path(data_dir) / SETTINGS_NAME, {})
    settings = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        if raw.get("check_interval") in CHECK_INTERVALS:
            settings["check_interval"] = raw["check_interval"]
        if raw.get("auto_update") in AUTO_UPDATE_MODES:
            settings["auto_update"] = raw["auto_update"]
        if isinstance(raw.get("backup_before_update"), bool):
            settings["backup_before_update"] = raw["backup_before_update"]
    return settings


def save_settings(data_dir, values):
    settings = load_settings(data_dir)
    if "check_interval" in values:
        if values["check_interval"] not in CHECK_INTERVALS:
            raise ValueError("ungültiges Prüfintervall")
        settings["check_interval"] = values["check_interval"]
    if "auto_update" in values:
        if values["auto_update"] not in AUTO_UPDATE_MODES:
            raise ValueError("ungültiger Update-Modus")
        settings["auto_update"] = values["auto_update"]
    if "backup_before_update" in values:
        if not isinstance(values["backup_before_update"], bool):
            raise ValueError("ungültiger Backup-Wert")
        settings["backup_before_update"] = values["backup_before_update"]
    atomic_write_json(Path(data_dir) / SETTINGS_NAME, settings)
    return settings


# ---------------------------------------------------------------- Versionen

def version_tuple(version):
    parts = [int(part) for part in str(version).split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def stable_versions(versions):
    """One release filter and numeric ordering for sources and cached UI data."""
    return sorted({v for v in versions if isinstance(v, str) and VERSION_RE.fullmatch(v)},
                  key=version_tuple, reverse=True)


def is_newer(candidate, current):
    if not VERSION_RE.fullmatch(str(candidate)) or not VERSION_RE.fullmatch(str(current)):
        return False
    return version_tuple(candidate) > version_tuple(current)


def is_patch_update(current, candidate):
    """Nur gleiche Major.Minor, hoehere Patch-Nummer."""
    if not is_newer(candidate, current):
        return False
    old, new = version_tuple(current), version_tuple(candidate)
    return new[:2] == old[:2] and new[2] > old[2]


# ---------------------------------------------------------------- Pruefen (nur lesend)

def validate_source_url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS or parsed.netloc != parsed.hostname:
        raise ValueError("Host nicht erlaubt")


class SourceRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_source_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_source(request, timeout):
    validate_source_url(request.full_url)
    return urllib.request.build_opener(SourceRedirectHandler()).open(request, timeout=timeout)


def http_json(url, timeout=FETCH_TIMEOUT):
    request = urllib.request.Request(url, headers={"User-Agent": "HA-Minecraft", "Accept": "application/json"})
    with open_source(request, timeout) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Antwort zu groß")
    return json.loads(raw.decode("utf-8"))


def _geyser_versions(pid, fetch_json):
    project = META[pid]["project"]
    data = fetch_json(f"https://download.geysermc.org/v2/projects/{project}")
    if not isinstance(data, dict) or data.get("project_id") != project:
        raise ValueError("falsches Projekt")
    items = data.get("versions")
    if not isinstance(items, list):
        raise ValueError("keine Versionsliste")
    found = set()
    for item in items:
        value = item.get("version") if isinstance(item, dict) else item
        if isinstance(value, str) and VERSION_RE.fullmatch(value):
            found.add(value)
    if not found:
        raise ValueError("keine gültige Version")
    return stable_versions(found)


def _geyser_entry(pid, version, fetch_json):
    """Hoechster Build einer Version mit sha256 fuer die Spigot-Datei (Hash aus der Quell-API)."""
    if not VERSION_RE.fullmatch(str(version)):
        raise ValueError("ungültige Version")
    project = META[pid]["project"]
    data = fetch_json(f"https://download.geysermc.org/v2/projects/{project}/versions/{version}/builds")
    builds = data.get("builds") if isinstance(data, dict) else data
    if not isinstance(builds, list):
        raise ValueError("keine Build-Liste")
    best = None
    for item in builds:
        if not isinstance(item, dict):
            continue
        number = item.get("build")
        downloads = item.get("downloads")
        spigot = downloads.get("spigot") if isinstance(downloads, dict) else None
        if not isinstance(spigot, dict):
            continue
        digest = str(spigot.get("sha256") or "").lower()
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        if best is None or number > best[0]:
            best = (number, digest)
    if best is None:
        raise ValueError("kein Build mit Prüfwert")
    return validate_entry(pid, {
        "version": version, "build": str(best[0]),
        "url": f"https://download.geysermc.org/v2/projects/{project}/versions/{version}/builds/{best[0]}/downloads/spigot",
        "filename": META[pid]["filename"], "hash_algorithm": "sha256", "hash": best[1]})


def _modrinth_entries(pid, fetch_json):
    project = META[pid]["project"]
    query = urllib.parse.urlencode({"loaders": json.dumps(sorted(MODRINTH_LOADERS))})
    releases = fetch_json(f"https://api.modrinth.com/v2/project/{project}/version?{query}")
    if not isinstance(releases, list):
        raise ValueError("keine Versionsliste")
    entries = {}
    for release in releases:
        if not isinstance(release, dict) or release.get("version_type") != "release":
            continue
        loaders = release.get("loaders")
        if not isinstance(loaders, list) or not any(loader in MODRINTH_LOADERS for loader in loaders if isinstance(loader, str)):
            continue
        # Modrinth labels current stable Spigot artifacts "2.14.0+spigot".
        # Only this platform suffix is accepted; prereleases remain excluded.
        match = re.fullmatch(r"[vV]?(\d+(?:\.\d+){1,3})(?:\+spigot)?", str(release.get("version_number") or ""))
        if not match:
            continue
        version = match.group(1)
        release_id = str(release.get("id") or "")
        files = release.get("files")
        if not isinstance(files, list):
            continue
        for item in files:
            if not isinstance(item, dict) or not PACKETEVENTS_FILE_RE.fullmatch(str(item.get("filename") or "")):
                continue
            hashes = item.get("hashes")
            if not isinstance(hashes, dict):
                continue
            try:
                entry = validate_entry(pid, {
                    "version": version, "build": "modrinth:" + release_id, "url": item.get("url"),
                    "filename": item.get("filename"), "hash_algorithm": "sha512",
                    "hash": hashes.get("sha512")})
            except ValueError:
                continue
            entries.setdefault(version, entry)
            break
    if not entries:
        raise ValueError("keine Version mit Prüfwert")
    return entries


class SourceOlderThanPin(ValueError):
    pass


def _error_text(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return f"Quelle: HTTP {exc.code}"
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, socket.gaierror):
        return ERR_DNS
    if isinstance(reason, TimeoutError):
        return ERR_TIMEOUT
    if isinstance(reason, ssl.SSLError):
        return ERR_TLS
    if isinstance(exc, OSError):
        return ERR_UNREACHABLE
    if isinstance(exc, (json.JSONDecodeError, UnicodeError)):
        return ERR_PARSE
    if isinstance(exc, SourceOlderThanPin):
        return ERR_OLDER
    return ERR_UNUSABLE


def check_source(pid, fetch_json):
    """Ergebnis fuer ein Plugin: latest (voller Eintrag), versions (neueste zuerst), entries."""
    if META[pid]["source"] == "geysermc":
        versions = _geyser_versions(pid, fetch_json)
        latest = _geyser_entry(pid, versions[0], fetch_json)
        entries = {latest["version"]: latest}
    else:
        entries = _modrinth_entries(pid, fetch_json)
        versions = stable_versions(entries)
        latest = entries[versions[0]]
        if is_newer(builtin_entry(pid)["version"], latest["version"]):
            # A truncated/changed source is an error, never a successful downgrade.
            raise SourceOlderThanPin(ERR_OLDER)
    versions = versions[:MAX_VERSIONS]
    return {"ok": True, "error": "", "latest": latest, "versions": versions,
            "entries": {v: e for v, e in entries.items() if v in versions}}


_CHECK_LOCK = threading.RLock()
_BACKGROUND = threading.Lock()
_OVERRIDE_LOCK = threading.Lock()


def load_check(data_dir):
    data = read_json(Path(data_dir) / CHECK_NAME, {})
    if not isinstance(data, dict) or data.get("schema") != CHECK_SCHEMA or not isinstance(data.get("plugins"), dict):
        return {"checked_at": 0, "plugins": {}}
    try:
        checked_at = float(data.get("checked_at") or 0)
    except (TypeError, ValueError):
        checked_at = 0.0
    return {"checked_at": checked_at, "plugins": data["plugins"]}


def check_due(settings, cache, now=None):
    interval = CHECK_INTERVALS.get(settings.get("check_interval"), 0)
    if not interval:
        return False
    now = time.time() if now is None else now
    checked_at = float(cache.get("checked_at") or 0)
    if not checked_at:
        return True
    age = now - checked_at
    return age >= interval


def run_check(data_dir, fetch_json=None, now=None):
    """Fragt alle Quellen lesend ab, cached das Ergebnis, schreibt hoechstens eine Logzeile."""
    fetch_json = fetch_json or http_json
    now = time.time() if now is None else now
    with _CHECK_LOCK:
        result = {"schema": CHECK_SCHEMA, "checked_at": now, "plugins": {}}
        unreachable = {}
        summary = []
        for pid in ORDER:
            source = META[pid]["source"]
            try:
                if source in unreachable:
                    raise unreachable[source]
                record = check_source(pid, fetch_json)
                summary.append(f"{META[pid]['label']} {record['latest']['version']}")
            except Exception as exc:
                # An HTTP error belongs to this endpoint, not the entire host.
                if isinstance(exc, OSError) and not isinstance(exc, urllib.error.HTTPError):
                    unreachable[source] = exc
                record = {"ok": False, "error": _error_text(exc), "latest": None, "versions": [], "entries": {}}
                summary.append(f"{META[pid]['label']} {record['error']}")
            result["plugins"][pid] = record
        try:
            atomic_write_json(Path(data_dir) / CHECK_NAME, result)
        except OSError as exc:
            summary.append(f"Cache nicht schreibbar ({exc})")
        log("Versionsprüfung: " + "; ".join(summary))
    return result


def maybe_check(data_dir, fetch_json=None, now=None):
    """Prueft nur, wenn laut Einstellung faellig. Gibt das Ergebnis oder None zurueck."""
    with _CHECK_LOCK:
        if check_due(load_settings(data_dir), load_check(data_dir), now):
            return run_check(data_dir, fetch_json, now)
    return None


def maybe_start_background_check(data_dir):
    """Fuer Seitenaufrufe: faellige Pruefung im Hintergrund starten, nie blockieren."""
    if not check_due(load_settings(data_dir), load_check(data_dir)):
        return False
    if not _BACKGROUND.acquire(blocking=False):
        return False

    def worker():
        try:
            maybe_check(str(data_dir))
        except Exception as exc:  # pragma: no cover - run_check faengt selbst
            log(f"Versionsprüfung fehlgeschlagen: {exc}")
        finally:
            _BACKGROUND.release()

    try:
        threading.Thread(target=worker, name="plugin-pins-check", daemon=True).start()
    except Exception:
        _BACKGROUND.release()
        raise
    return True


# ---------------------------------------------------------------- Wahl (Override)

def _write_override(data_dir, override):
    atomic_write_json(Path(data_dir) / OVERRIDE_NAME, override)


def set_override(data_dir, pid, entry):
    """Setzt die Wahl; entspricht sie dem eingebauten Pin, wird der Override-Eintrag geloescht."""
    entry = validate_entry(pid, entry)
    with _OVERRIDE_LOCK:
        override = load_override(data_dir)
        if entry == builtin_entry(pid):
            override.pop(pid, None)
        else:
            override[pid] = entry
        _write_override(data_dir, override)
    return entry


def reset_override(data_dir, pid):
    if pid not in META:
        raise ValueError("unbekanntes Plugin")
    with _OVERRIDE_LOCK:
        override = load_override(data_dir)
        override.pop(pid, None)
        _write_override(data_dir, override)


def choose_version(data_dir, pid, version, fetch_json=None):
    """Version aus der Liste des Pruef-Caches waehlen; der Hash kommt aus der Quell-API."""
    if pid not in META:
        raise ValueError("unbekanntes Plugin")
    version = str(version or "")
    if not VERSION_RE.fullmatch(version):
        raise ValueError("ungültige Version")
    record = load_check(data_dir)["plugins"].get(pid)
    if not isinstance(record, dict) or version not in (record.get("versions") or []):
        raise ValueError("Version steht nicht in der geprüften Liste")
    entry = (record.get("entries") or {}).get(version)
    if entry is None and META[pid]["source"] == "geysermc":
        entry = _geyser_entry(pid, version, fetch_json or http_json)
    if entry is None:
        raise ValueError("kein Prüfwert für diese Version bekannt")
    return set_override(data_dir, pid, entry)


def update_to_latest(data_dir, pid):
    if pid not in META:
        raise ValueError("unbekanntes Plugin")
    record = load_check(data_dir)["plugins"].get(pid)
    latest = record.get("latest") if isinstance(record, dict) else None
    if not latest:
        raise ValueError("keine neuere Version bekannt")
    return set_override(data_dir, pid, latest)


def apply_auto_update(data_dir, active, settings=None, fetch_json=None):
    """Auto-Update: nur Patch-Versionen, nur mit Hash aus dem Pruef-Cache. Gibt Liste der Updates zurueck."""
    settings = settings or load_settings(data_dir)
    if settings.get("auto_update") != "patch":
        return []
    cache = load_check(data_dir)
    updated = []
    for pin in effective_pins(data_dir):
        if not active.get(pin["condition"], False):
            continue
        record = cache["plugins"].get(pin["id"])
        if not isinstance(record, dict) or not record.get("ok"):
            continue
        candidates = [version for version in record.get("versions", [])
                      if is_patch_update(pin["version"], version)]
        if not candidates:
            continue
        version = max(candidates, key=version_tuple)
        try:
            entry = record.get("entries", {}).get(version)
            if entry is None and META[pin["id"]]["source"] == "geysermc":
                entry = _geyser_entry(pin["id"], version, fetch_json or http_json)
            entry = validate_entry(pin["id"], entry)
        except ValueError:
            continue
        if is_patch_update(pin["version"], entry["version"]):
            set_override(data_dir, pin["id"], entry)
            updated.append(f"{META[pin['id']]['label']} {pin['version']} -> {entry['version']}")
    if updated:
        log("Automatisches Update (nur Patch) vorgemerkt: " + ", ".join(updated))
    return updated


# ---------------------------------------------------------------- Installation

def file_hash(path, algorithm):
    digest = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def matching_files(plugins, pin):
    """Identity from the JAR, including service-renamed and disabled files."""
    candidates = list(plugins.glob("*.jar")) + list(plugins.glob("*.jar.disabled"))
    candidates += list((plugins.parent / "plugins-disabled").glob("*.jar"))
    return [p for p in sorted(candidates, key=lambda i: str(i).lower())
            if p.is_file() and not p.is_symlink() and jar_identity(p) == pin["id"]]


def jar_identity(path):
    try:
        with zipfile.ZipFile(path) as jar:
            for name in ("paper-plugin.yml", "plugin.yml"):
                if name not in jar.namelist() or jar.getinfo(name).file_size > 512 * 1024:
                    continue
                try:
                    data = yaml.safe_load(jar.read(name).decode("utf-8"))
                    value = data.get("name") if isinstance(data, dict) else None
                    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", value):
                        return value.lower()
                except (ValueError, yaml.YAMLError):
                    continue
    except (OSError, ValueError, zipfile.BadZipFile):
        pass
    return ""


def disabled_state(data_dir, pid, files):
    """Explicit intent wins; disabled archive copies alone do not disable active JARs."""
    state = Path(data_dir) / "plugin-service"
    registry = read_json(state / "registry.json", {})
    pending = read_json(state / "pending.json", {})
    record = registry.get(pid, {}) if isinstance(registry, dict) else {}
    request = pending.get(pid, {}) if isinstance(pending, dict) else {}
    if request.get("action") == "disable" or request.get("user_disabled") or record.get("user_disabled"):
        return True
    if request.get("action") == "install":
        return False
    if record.get("enabled") is False:
        return True
    return bool(files) and not any(p.parent == Path(data_dir) / "plugins" and p.suffix == ".jar" for p in files)


def _remote_bytes(url):
    request = urllib.request.Request(url, headers={"User-Agent": "HA-Minecraft"})
    with open_source(request, timeout=30) as response:
        content = response.read(128 * 1024 * 1024 + 1)
    if len(content) > 128 * 1024 * 1024:
        raise ValueError("Plugin download too large")
    return content


def backup_old_files(backup_dir, pid, files, keep=6):
    """Minimales Backup vor einem Update: Kopie der alten JARs (nicht das Welt-Backup, siehe Doku)."""
    try:
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for index, path in enumerate(files):
            shutil.copy2(path, backup_dir / f"{pid}-{stamp}-{index}-{path.name}")
        old = sorted(backup_dir.glob(f"{pid}-*"), key=lambda item: item.stat().st_mtime, reverse=True)
        for path in old[keep:]:
            path.unlink()
        return True
    except OSError as exc:
        log(f"{pid}: Backup der alten Datei fehlgeschlagen ({exc}); nichts installiert")
        return False


def ensure_pin(plugins, pin, fetch, report=None, backup_dir=None):
    """Gibt 'present', 'installed' oder 'failed' zurueck; wirft nie. `report` nimmt Details auf."""
    report = report if report is not None else {}
    label = f"{pin['name']} {pin['version']}"
    expected = pin["hash"].lower()
    algorithm = pin["hash_algorithm"]
    target = plugins / pin["filename"]
    existing = matching_files(plugins, pin)
    disabled = disabled_state(plugins.parent, pin["id"], existing)
    if disabled:
        target = plugins.parent / "plugins-disabled" / pin["filename"]
    report["disabled"] = disabled
    # A plausible filename must never allow overwriting another plugin identity.
    if target.exists() and target not in existing:
        report["error"] = "Zieldatei gehört nicht zum Plugin, nichts installiert"
        return "failed"
    good = []
    for path in existing:
        try:
            if file_hash(path, algorithm) == expected:
                good.append(path)
        except OSError as exc:
            log(f"{label}: {path.name} nicht lesbar: {exc}")
    if good and any((path.parent == plugins and path.suffix == ".jar") != disabled for path in good):
        good = [path for path in good if (path.parent == plugins and path.suffix == ".jar") != disabled]
        keep = target if target in good else good[0]
        _remove_stale(existing, keep)
        log(f"{label}: {keep.name} entspricht dem Pin, kein Download")
        report["filename"] = keep.name
        report["path"] = str(keep.relative_to(plugins.parent)).replace("\\", "/")
        return "present"
    temp = None
    try:
        plugins.mkdir(parents=True, exist_ok=True)
        content = good[0].read_bytes() if good else fetch(pin["url"])
        received = hashlib.new(algorithm, content).hexdigest()
        if received != expected:
            log(f"{label}: {algorithm}-Abweichung, nicht installiert (erwartet {expected}, erhalten {received})")
            report["error"] = ERR_HASH
            return "failed"
        handle = tempfile.NamedTemporaryFile(dir=plugins, prefix="." + pin["filename"] + ".", suffix=".tmp", delete=False)
        temp = Path(handle.name)
        with handle:
            handle.write(content)
        if jar_identity(temp) != pin["id"]:
            report["error"] = "Interner Plugin-Name stimmt nicht, nichts installiert"
            return "failed"
        if backup_dir is not None and existing and not backup_old_files(backup_dir, pin["id"], existing):
            report["error"] = ERR_BACKUP
            return "failed"
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temp, target)
        temp = None
        _remove_stale(matching_files(plugins, pin), target)
        log(f"{label} (Build {pin['build']}) installiert als {pin['filename']}")
        report["filename"] = pin["filename"]
        report["path"] = str(target.relative_to(plugins.parent)).replace("\\", "/")
        return "installed"
    except Exception as exc:  # Netz, HTTP, Dateisystem: Start darf nie scheitern
        log(f"{label}: Download/Installation fehlgeschlagen ({type(exc).__name__}: {exc}); vorhandene Datei bleibt")
        report["error"] = ERR_DOWNLOAD
        return "failed"
    finally:
        if temp is not None:
            try:
                temp.unlink()
            except OSError:
                pass


def _remove_stale(existing, keep):
    for path in existing:
        if path != keep:
            try:
                path.unlink()
                log(f"Alte Datei entfernt: {path.name}")
            except OSError as exc:
                log(f"Alte Datei {path.name} nicht entfernbar: {exc}")


def record_state(data_dir, outcomes, now=None):
    """Statusdatei fuer die Oberflaeche: welche Version liegt tatsaechlich in plugins/."""
    path = Path(data_dir) / STATE_NAME
    state = read_json(path, {})
    state = state if isinstance(state, dict) else {}
    stamp = time.time() if now is None else now
    for pid, (status, pin, report) in outcomes.items():
        if status in ("present", "installed"):
            state[pid] = {"version": pin["version"], "filename": report.get("filename") or pin["filename"],
                          "source": pin.get("source", "builtin"), "error": "", "error_version": "", "at": stamp}
            state[pid]["path"] = report.get("path") or "plugins/" + state[pid]["filename"]
            state[pid]["disabled"] = report.get("disabled", False)
            state[pid]["fingerprint"] = file_fingerprint(Path(data_dir) / state[pid]["path"])
        else:
            previous = state.get(pid) if isinstance(state.get(pid), dict) else {}
            previous.update({"error": report.get("error") or ERR_DOWNLOAD, "error_version": pin["version"], "at": stamp})
            state[pid] = previous
    try:
        atomic_write_json(path, state)
    except OSError as exc:
        log(f"Status nicht schreibbar: {exc}")


def ensure_pins(data_dir, *, bedrock=False, grim=False, fetch=None, pins=None):
    """Installiert die zur Konfiguration passenden Pins; Ergebnis: {id: Status}."""
    fetch = fetch or _remote_bytes
    if pins is None:
        ignored = []
        pins = effective_pins(data_dir, ignored)
        for pid in ignored:
            log(f"{META[pid]['label']}: ungültiger Override ignoriert, eingebauter Pin gilt")
    active = {"bedrock": bool(bedrock), "grim": bool(grim)}
    plugins = Path(data_dir) / "plugins"
    backup_dir = Path(data_dir) / BACKUP_DIR_NAME if load_settings(data_dir)["backup_before_update"] else None
    result = {}
    outcomes = {}
    for pin in pins:
        if not active.get(pin["condition"], False):
            continue
        report = {}
        try:
            with _service.locked(data_dir) as service_state:
                result[pin["id"]] = ensure_pin(plugins, pin, fetch, report, backup_dir)
                if result[pin["id"]] in {"present", "installed"}:
                    registry = read_json(service_state / "registry.json", {})
                    # Retain user_disabled; refresh provenance so restore verifies the new bytes.
                    record = registry.get(pin["id"])
                    if isinstance(record, dict):
                        path = Path(data_dir) / report["path"]
                        record.update(version=jar_version(path) or pin["version"],
                                      sha512=file_hash(path, "sha512"), enabled=not report["disabled"])
                        atomic_write_json(service_state / "registry.json", registry)
        except Exception as exc:  # pragma: no cover - ensure_pin faengt selbst
            log(f"{pin['name']}: unerwarteter Fehler {exc}")
            result[pin["id"]] = "failed"
        outcomes[pin["id"]] = (result[pin["id"]], pin, report)
    if outcomes:
        record_state(data_dir, outcomes)
    return result


def preflight(data_dir, bedrock=False, grim=False, fetch_json=None):
    """Vor ensure: faellige Versionspruefung, dann Auto-Update (nur Patch). Wirft nie."""
    try:
        settings = load_settings(data_dir)
        maybe_check(data_dir, fetch_json)
        apply_auto_update(data_dir, {"bedrock": bool(bedrock), "grim": bool(grim)}, settings, fetch_json)
    except Exception as exc:
        log(f"Versionsprüfung/Auto-Update übersprungen ({type(exc).__name__}: {exc})")


# ---------------------------------------------------------------- Status fuer die Oberflaeche

def file_fingerprint(path):
    """Guenstiger Abgleich: extern ersetzte/veraenderte JARs machen den Status ungueltig."""
    try:
        info = path.stat()
        return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    except OSError:
        return None


def installed_version_number(value):
    """Comparable numeric part; retain the complete descriptor value for display."""
    match = re.fullmatch(r"[vV]?(\d+(?:\.\d+){1,3})(?:[-+][A-Za-z0-9._+-]+)?(?: \([A-Za-z0-9._+-]+\))?", str(value))
    return match.group(1) if match else None


def jar_version(path):
    """Read bounded descriptors/manifest; preserve SNAPSHOT and build information."""
    try:
        with zipfile.ZipFile(path) as jar:
            for name in ("paper-plugin.yml", "plugin.yml", "META-INF/MANIFEST.MF"):
                if name not in jar.namelist() or jar.getinfo(name).file_size > 512 * 1024:
                    continue
                try:
                    raw = jar.read(name).decode("utf-8")
                    if name.endswith(".MF"):
                        # Manifest continuation lines start with a single space.
                        main = raw.replace("\r\n", "\n").replace("\n ", "").split("\n\n", 1)[0]
                        fields = dict(line.split(": ", 1) for line in main.splitlines() if ": " in line)
                        version = fields.get("Implementation-Version", "").strip()
                    else:
                        data = yaml.safe_load(raw)
                        version = str(data.get("version") or "").strip() if isinstance(data, dict) else ""
                    if len(version) <= 160 and installed_version_number(version):
                        return version
                except (ValueError, yaml.YAMLError):
                    continue
    except (OSError, ValueError, zipfile.BadZipFile, yaml.YAMLError):
        pass
    return None


def installed_info(data_dir, pid, state=None):
    """(Version oder None, Quelle oder None) der tatsaechlich in plugins/ liegenden Datei."""
    state = read_json(Path(data_dir) / STATE_NAME, {}) if state is None else state
    plugins = Path(data_dir) / "plugins"
    entry = state.get(pid) if isinstance(state, dict) else None
    pin = next(p for p in PINS if p["id"] == pid)
    files = matching_files(plugins, pin)
    # Prefer the actual active file over service rollback copies.
    files.sort(key=lambda path: (path.parent != plugins or path.suffix != ".jar", path.name.lower()))
    for path in files:
        version = jar_version(path)
        source = None
        if isinstance(entry, dict) and entry.get("fingerprint") == file_fingerprint(path) \
                and entry.get("path", "plugins/" + str(entry.get("filename", ""))) == str(path.relative_to(Path(data_dir))).replace("\\", "/"):
            source = entry.get("source")
            version = version or entry.get("version")
        if version:
            return version, source
        match = re.search(r"\d+(?:\.\d+){1,3}", path.name)
        if match:
            return match.group(0), None
    return None, None


def status_rows(data_dir):
    """Zeilen fuer die Tabelle: Status fest berechnet aus Pins, Override, Installiert und Pruef-Cache."""
    cache = load_check(data_dir)
    override = load_override(data_dir)
    state = read_json(Path(data_dir) / STATE_NAME, {})
    state = state if isinstance(state, dict) else {}
    checked = bool(cache.get("checked_at"))
    rows = []
    for pin in PINS:
        pid = pin["id"]
        meta = META[pid]
        target = override.get(pid) or builtin_entry(pid)
        chosen = pid in override and override[pid] != builtin_entry(pid)
        installed_version, installed_source = installed_info(data_dir, pid, state)
        record = cache["plugins"].get(pid) if isinstance(cache["plugins"].get(pid), dict) else None
        latest = (record.get("latest") or {}).get("version") if record else None
        check_error = record.get("error") if record and not record.get("ok", True) else ""
        entry = state.get(pid) if isinstance(state.get(pid), dict) else {}
        install_error = entry.get("error") if entry.get("error") and entry.get("error_version") == target["version"] else ""
        update = bool(latest) and is_newer(latest, target["version"])
        if install_error:
            code, text = "error", install_error
        elif check_error:
            code, text = "error", check_error
        elif chosen or (installed_version is not None and
                        version_tuple(installed_version_number(installed_version)) != version_tuple(pin["version"])):
            code, text = "differs", "weicht vom Add-on ab"
        elif update:
            code, text = "update", "Update verfügbar"
        elif not record:
            code, text = "unchecked", "noch nicht geprüft"
        else:
            code, text = "ok", "aktuell"
        installed_text = installed_version or "unbekannt"
        if installed_source == "override":
            installed_text += " (von dir gewählt)"
        rows.append({
            "id": pid, "label": meta["label"], "subtitle": meta["subtitle"], "condition": meta["condition"],
            "builtin": pin["version"], "target": target["version"], "installed": installed_text,
            "latest": latest or "–", "latest_version": latest or "", "status": code, "status_text": text,
            "update": update, "chosen": chosen, "versions": stable_versions((record or {}).get("versions") or []),
            "checked": checked,
        })
        files = matching_files(Path(data_dir) / "plugins", pin)
        disabled = disabled_state(data_dir, pid, files)
        number = installed_version_number(installed_version) if installed_version else None
        needs_install = not files
        needs_change = bool(files) and (number is None or version_tuple(number) != version_tuple(target["version"]))
        if needs_install:
            action = "install"
        elif needs_change:
            action = "update" if number and is_newer(target["version"], number) else "switch"
        else:
            action = "update" if update else "none"
        # Applying a selected target differs from choosing the newest source release.
        request_action = "install" if needs_install or needs_change else "update" if update else ""
        rows[-1].update(installed_version=installed_version, installed_present=bool(files), disabled=disabled,
                        action=action, needs_install=needs_install, needs_change=needs_change,
                        action_request=request_action,
                        action_version=target["version"] if request_action == "install" else latest if request_action else "",
                        apply_action="install", update_action="update", select_action="select", reset_action="reset",
                        action_endpoint="./plugin_pins_action", action_plugin=pid)
    return rows


def pending_updates(rows, active):
    """Zeilen mit Update fuer aktive Plugins (Dashboard-Hinweis)."""
    return [row for row in rows if row["update"] and active.get(row["condition"], False)]


def format_check_time(timestamp, now=None):
    if not timestamp:
        return "noch nie"
    now = time.time() if now is None else now
    moment, today = time.localtime(timestamp), time.localtime(now)
    clock = time.strftime("%H:%M", moment)
    if moment[:3] == today[:3]:
        return f"heute {clock}"
    if moment[:3] == time.localtime(now - 86400)[:3]:
        return f"gestern {clock}"
    return time.strftime("%d.%m.%Y ", moment) + clock


# ---------------------------------------------------------------- Grim / CLI

def _load_security():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import security  # eigene Policy: effective_anticheat_config
    return security


def resolve_grim(options_file, fallback, load_security=_load_security):
    """Grim aktiv laut effective_anticheat_config (Profil off schaltet Grim ab).

    Ist die Optionsdatei nicht lesbar/leer oder die Policy nicht berechenbar,
    gilt der Rueckfall (Optionen security_enabled && grim_enabled aus dem Aufrufer).
    """
    try:
        data = json.loads(Path(options_file).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not data:
            raise ValueError("Optionen leer oder kein Objekt")
        security = load_security()
        effective = security.effective_anticheat_config(data)
        return bool(effective.get("security_enabled") and security.bool_option(effective, "grim_enabled", True))
    except Exception as exc:  # unlesbar, ungueltiges Profil, Importfehler
        log(f"Grim-Status aus effective_anticheat_config nicht ermittelbar ({type(exc).__name__}: {exc}); Rueckfall auf Optionen: {'aktiv' if fallback else 'aus'}")
        return bool(fallback)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["ensure"])
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--bedrock", default="FALSE")
    parser.add_argument("--grim", default="FALSE", help="Rueckfall: security_enabled && grim_enabled aus den Optionen")
    parser.add_argument("--options-file", default="")
    args = parser.parse_args()
    grim = args.grim.upper() == "TRUE"
    if args.options_file:
        grim = resolve_grim(args.options_file, grim)
    bedrock = args.bedrock.upper() == "TRUE"
    preflight(args.data_dir, bedrock, grim)
    ensure_pins(args.data_dir, bedrock=bedrock, grim=grim)
    return 0


if __name__ == "__main__":
    sys.exit(main())

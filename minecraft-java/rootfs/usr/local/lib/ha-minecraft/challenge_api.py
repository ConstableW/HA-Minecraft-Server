#!/usr/bin/env python3
"""Challenge API: pure functions the UI binds to later (no HTML, no HTTP).

All writes go through challenge_machine (file lock + atomic tmp/os.replace).
Times are stored in UTC; *_local inputs are wall times in the configured zone.
"""
import copy
import json
import re
import sys
from datetime import timedelta
from pathlib import Path

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

import challenge_machine as machine  # noqa: E402
import challenge_rewards as rewards  # noqa: E402


CATALOG_PATH = Path(__file__).resolve().with_name("challenges_catalog.json")
SCHEMA_PATH = Path(__file__).resolve().with_name("challenges_catalog.schema.json")
EXPORT_FORMAT = "hassos-challenges"
IMPORT_MAX_BYTES = 1_000_000
WINNER_MODE_TEXT = {
    "first_completion": "wer alle Ziele zuerst erreicht",
    "highest_value_at_end": "höchster Wert bei Ende (Gleichstand: wer ihn früher erreicht hat)",
    "individual_completion": "alle, die die Ziele erreichen",
}
START_TEXT = {"manual": "manuell", "immediate": "sofort"}
TEMPLATE_OVERRIDE_KEYS = {
    "name", "description", "target_value", "target_unit", "objectives", "duration_days", "duration_hours",
    "duration_seconds", "start", "start_local", "end_local", "end_mode", "reward_selection", "reward_pool",
    "exclude_ops", "excluded_profiles", "login_text", "status", "challenge_id", "icon",
}
ACTIVE_BLOCKED_KEYS = {"start_mode", "start_at", "start_local", "start", "winner_mode", "ranking_objective_id"}


class ChallengeValidationError(ValueError):
    def __init__(self, errors, field_errors=None):
        super().__init__("; ".join(errors))
        self.errors = list(errors)
        self.field_errors = dict(field_errors or {})


# --------------------------------------------------------------------------- mini JSON schema

def _schema_errors(instance, schema, root, path="$"):
    """Subset of JSON Schema (draft 2020-12) used by challenges_catalog.schema.json."""
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            return [f"{path}: nicht unterstützte Referenz {ref}"]
        return _schema_errors(instance, root["$defs"][ref[len("#/$defs/"):]], root, path)
    errors = []
    expected = schema.get("type")
    if expected:
        types = expected if isinstance(expected, list) else [expected]
        checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
        }
        if not any(checks[item](instance) for item in types):
            return [f"{path}: erwartet {'/'.join(types)}"]
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: muss {schema['const']!r} sein")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: Wert {instance!r} ist nicht erlaubt")
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: zu kurz")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: zu lang (max. {schema['maxLength']})")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: Format ungültig")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: kleiner als {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: größer als {schema['maximum']}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: mindestens {schema['minItems']} Einträge")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: höchstens {schema['maxItems']} Einträge")
        if schema.get("uniqueItems") and len({json.dumps(item, sort_keys=True) for item in instance}) != len(instance):
            errors.append(f"{path}: Einträge doppelt")
        if "items" in schema:
            for index, item in enumerate(instance):
                errors.extend(_schema_errors(item, schema["items"], root, f"{path}[{index}]"))
    if isinstance(instance, dict):
        for key in schema.get("required") or []:
            if key not in instance:
                errors.append(f"{path}: Feld '{key}' fehlt")
        properties = schema.get("properties") or {}
        for key, value in instance.items():
            if key in properties:
                errors.extend(_schema_errors(value, properties[key], root, f"{path}.{key}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unbekanntes Feld '{key}'")
            elif isinstance(schema.get("additionalProperties"), dict):
                errors.extend(_schema_errors(value, schema["additionalProperties"], root, f"{path}.{key}"))
    for sub in schema.get("allOf") or []:
        errors.extend(_schema_errors(instance, sub, root, path))
    if "if" in schema and not _schema_errors(instance, schema["if"], root, path):
        errors.extend(_schema_errors(instance, schema.get("then") or {}, root, path))
    return errors


def load_schema(path=None):
    return json.loads(Path(path or SCHEMA_PATH).read_text(encoding="utf-8"))


def schema_errors(instance, definition=None, schema=None):
    schema = schema or load_schema()
    target = schema["$defs"][definition] if definition else schema
    return _schema_errors(instance, target, schema)


# --------------------------------------------------------------------------- catalog

def duration_seconds(duration):
    duration = duration or {}
    return int(duration.get("days") or 0) * 86400 + int(duration.get("hours") or 0) * 3600


def template_payload(template):
    """Template -> challenge payload (schema version 2), without overrides."""
    pool = template.get("rewards") or {}
    return {
        "name": template.get("name"),
        "description": template.get("description") or "",
        "category": template.get("category") or "general",
        "difficulty": template.get("difficulty") or "",
        "icon": template.get("icon") or "mdi:trophy",
        "template_id": template.get("id"),
        "objectives": [
            {
                "id": item.get("id"),
                "name": item.get("name") or "",
                "metric": item.get("metric"),
                "material": item.get("material") or "",
                "target_value": item.get("target"),
                "target_unit": item.get("unit"),
                "world_scope": item.get("world_scope") or "all",
            }
            for item in template.get("objectives") or []
        ],
        "winner_mode": template.get("winner_mode"),
        "ranking_objective_id": template.get("ranking_objective_id") or "",
        "start_mode": "manual",
        "end_mode": template.get("end_mode") or "duration",
        "duration_seconds": duration_seconds(template.get("recommended_duration")),
        "reward_pool": {"selection": pool.get("selection") or "fixed", "rotation_key": pool.get("rotation_key") or "", "bundles": pool.get("pool") or []},
        "login_text": template.get("login_text") or "",
        "exclude_ops": False,
        "status": "planned",
    }


def load_catalog(path=None, schema_path=None):
    """Load and validate the catalog. Broken templates/packages are skipped and reported, never fatal."""
    result = {"templates": {}, "packages": {}, "errors": []}
    try:
        data = json.loads(Path(path or CATALOG_PATH).read_text(encoding="utf-8"))
        schema = load_schema(schema_path)
    except (OSError, ValueError) as exc:
        result["errors"].append(f"Katalog nicht lesbar: {exc}")
        _log_catalog_errors(result["errors"])
        return result
    if not isinstance(data, dict) or not isinstance(data.get("templates"), list) or not isinstance(data.get("packages"), list):
        result["errors"].append("Katalog: 'templates' und 'packages' müssen Listen sein.")
        _log_catalog_errors(result["errors"])
        return result
    for index, template in enumerate(data["templates"]):
        label = f"Vorlage {template.get('id') if isinstance(template, dict) else index}"
        errors = _schema_errors(template, schema["$defs"]["template"], schema, f"templates[{index}]")
        if not errors:
            normalized = machine.normalize_challenge({**template_payload(template), "challenge_id": template["id"]})
            errors = machine.validate_challenge(normalized)["errors"]
        if not errors and template["id"] in result["templates"]:
            errors = ["ID doppelt"]
        if errors:
            result["errors"].append(f"{label} übersprungen: {'; '.join(errors)}")
            continue
        result["templates"][template["id"]] = template
    for index, package in enumerate(data["packages"]):
        label = f"Paket {package.get('id') if isinstance(package, dict) else index}"
        errors = _schema_errors(package, schema["$defs"]["package"], schema, f"packages[{index}]")
        if not errors:
            missing = [item["template_id"] for item in package["templates"] if item["template_id"] not in result["templates"]]
            if missing:
                errors = [f"Vorlage(n) fehlen: {', '.join(missing)}"]
        if errors:
            result["errors"].append(f"{label} übersprungen: {'; '.join(errors)}")
            continue
        result["packages"][package["id"]] = package
    _log_catalog_errors(result["errors"])
    return result


def _log_catalog_errors(errors):
    for message in errors:
        print(f"[challenge-katalog] {message}", file=sys.stderr)


def _catalog(catalog):
    return catalog if isinstance(catalog, dict) and "templates" in catalog else load_catalog()


def list_templates(catalog=None):
    catalog = _catalog(catalog)
    result = []
    for template in catalog["templates"].values():
        challenge = machine.normalize_challenge({**template_payload(template), "challenge_id": template["id"]})
        result.append(
            {
                "id": template["id"],
                "name": template["name"],
                "description": template.get("description") or "",
                "category": template["category"],
                "difficulty": template["difficulty"],
                "icon": template.get("icon") or "mdi:trophy",
                "duration_seconds": duration_seconds(template["recommended_duration"]),
                "duration_text": machine.format_duration(duration_seconds(template["recommended_duration"])),
                "objectives": [{**objective, "text": machine.objective_text(objective)} for objective in challenge["objectives"]],
                "winner_mode": template["winner_mode"],
                "winner_text": WINNER_MODE_TEXT.get(template["winner_mode"], template["winner_mode"]),
                "reward_selection": challenge["reward_pool"]["selection"],
                "reward_texts": [rewards.describe_bundle(bundle) for bundle in challenge["reward_pool"]["bundles"]],
                "login_text": template.get("login_text") or "",
            }
        )
    return result


def list_packages(catalog=None):
    catalog = _catalog(catalog)
    result = []
    for package in catalog["packages"].values():
        result.append(
            {
                "id": package["id"],
                "name": package["name"],
                "description": package.get("description") or "",
                "duration_seconds": duration_seconds(package["duration"]),
                "duration_text": machine.format_duration(duration_seconds(package["duration"])),
                "templates": [
                    {"template_id": item["template_id"], "name": catalog["templates"][item["template_id"]]["name"], "overrides": item.get("overrides") or {}}
                    for item in package["templates"]
                ],
            }
        )
    return result


def reward_catalog():
    """Whitelists for the UI (no free commands)."""
    return {
        "types": dict(rewards.REWARD_TYPES),
        "items": dict(rewards.ITEMS),
        "particles": dict(rewards.PARTICLES),
        "perks": {key: value["label"] for key, value in rewards.PERKS.items()},
        "limits": {
            "item_amount": rewards.ITEM_MAX_AMOUNT,
            "xp_levels": rewards.XP_MAX_LEVELS,
            "perk_days": rewards.PERK_MAX_DAYS,
            "trail_days": rewards.TRAIL_MAX_DAYS,
            "announcement_length": rewards.ANNOUNCEMENT_MAX_LEN,
        },
    }


def metrics():
    """Metrics offered for new objectives (internal ones like external_progress are not listed)."""
    return copy.deepcopy([metric for metric in machine.METRICS if metric.get("offered", True)])


# --------------------------------------------------------------------------- payload helpers

def apply_time_inputs(payload, changes, tz_name=None, now=None):
    """Translate start/end inputs (local wall time, 'now', durations) into stored UTC fields."""
    now = machine.to_utc(now)
    if changes.get("start") == "now":
        payload["start_mode"] = "immediate"
        payload["start_at"] = ""
    if changes.get("start_local"):
        payload["start_mode"] = "scheduled"
        payload["start_at"] = machine.iso(machine.local_to_utc(changes["start_local"], tz_name))
    if changes.get("end_local"):
        payload["end_mode"] = "scheduled"
        payload["end_at"] = machine.iso(machine.local_to_utc(changes["end_local"], tz_name))
    if any(key in changes for key in ("duration_days", "duration_hours")):
        seconds = int(changes.get("duration_days") or 0) * 86400 + int(changes.get("duration_hours") or 0) * 3600
        payload["end_mode"] = "duration"
        payload["duration_seconds"] = seconds
    return payload


def apply_overrides(payload, overrides, tz_name=None, now=None):
    overrides = dict(overrides or {})
    unknown = sorted(set(overrides) - TEMPLATE_OVERRIDE_KEYS)
    if unknown:
        raise ChallengeValidationError([f"Unbekannte Überschreibung: {', '.join(unknown)}"])
    payload = copy.deepcopy(payload)
    for key in ("name", "description", "icon", "login_text", "exclude_ops", "excluded_profiles", "status", "challenge_id", "duration_seconds", "end_mode"):
        if key in overrides:
            payload[key] = overrides[key]
    if "objectives" in overrides:
        payload["objectives"] = copy.deepcopy(overrides["objectives"])
    if payload.get("objectives") and ("target_value" in overrides or "target_unit" in overrides):
        first = payload["objectives"][0]
        if "target_value" in overrides:
            first["target_value"] = overrides["target_value"]
        if "target_unit" in overrides:
            first["target_unit"] = overrides["target_unit"]
        first.pop("target", None)
    if "reward_pool" in overrides:
        payload["reward_pool"] = copy.deepcopy(overrides["reward_pool"])
    if "reward_selection" in overrides:
        payload.setdefault("reward_pool", {})["selection"] = overrides["reward_selection"]
    try:
        return apply_time_inputs(payload, overrides, tz_name, now)
    except ValueError as exc:
        raise ChallengeValidationError([f"Zeit: {exc}"]) from exc


def strip_internal_targets(payload):
    """API inputs are human values; a stale internal 'target' must never win."""
    for objective in payload.get("objectives") or []:
        if isinstance(objective, dict) and objective.get("target_value") not in (None, ""):
            objective.pop("target", None)
    return payload


def summary_text(challenge, tz_name=None, reward_state=None):
    goals = "; ".join(machine.objective_text(item) for item in challenge.get("objectives") or [])
    difficulty = f" ({challenge['difficulty']})" if challenge.get("difficulty") else ""
    if challenge.get("start_mode") == "scheduled" and challenge.get("start_at"):
        start = machine.format_local(challenge["start_at"], tz_name)
    else:
        start = START_TEXT.get(challenge.get("start_mode"), challenge.get("start_mode"))
    pool = challenge.get("reward_pool") or {}
    bundles = [rewards.describe_bundle(bundle) for bundle in pool.get("bundles") or []]
    if not bundles:
        reward_part = "keine"
    elif pool.get("selection") == "round_robin" and len(bundles) > 1:
        reward_part = "reihum: " + " / ".join(bundles)
    else:
        reward_part = bundles[0]
    ops = "OPs ausgeschlossen" if challenge.get("exclude_ops") else "OPs nehmen teil"
    return (
        f"{challenge.get('name')}{difficulty}: {goals}. Gewinner: {WINNER_MODE_TEXT.get(challenge.get('winner_mode'), challenge.get('winner_mode'))}. "
        f"Start: {start}. Ende: {machine.end_text(challenge, tz_name)}. Belohnung: {reward_part}. {ops}."
    )


def _validated(paths, payload, previous=None):
    challenge = machine.normalize_challenge(strip_internal_targets(copy.deepcopy(payload)), previous=previous)
    validation = machine.validate_challenge(challenge)
    # Internal metrics (no caller in the product) are not offered; they stay valid so existing data keeps working,
    # but a new objective with one is flagged because nothing counts it automatically.
    existing = {item.get("id") for item in (previous or {}).get("objectives") or [] if (machine.METRICS_BY_ID.get(item.get("metric")) or {}).get("offered") is False}
    for index, objective in enumerate(challenge.get("objectives") or []):
        metric = machine.METRICS_BY_ID.get(objective.get("metric"))
        if metric and metric.get("offered") is False and objective.get("id") not in existing:
            validation["warnings"].append(f"Ziel {index + 1}: Interne Metrik '{metric['id']}' wird nicht automatisch gezählt (nur über record_progress_event).")
    return challenge, validation


def _creation_payload(payload):
    """New challenges are drafts/planned ones; state fields of the input never take effect.

    Only status draft/planned is accepted (anything else is an error, not silently changed);
    winners, progress, start/end timestamps etc. are dropped. Starting is start()/scheduler only.
    """
    payload = copy.deepcopy(payload or {})
    status = payload.get("status")
    if status not in (None, "", "draft", "planned"):
        raise ChallengeValidationError(
            [f"Status '{status}' ist bei der Anlage nicht erlaubt (nur draft oder planned); Start über start() oder den Zeitplan."],
            {"status": "Nur Entwurf oder geplant."},
        )
    for key in machine.RUNTIME_KEYS + ("final_progress", "archived_at", "archive_reason", "progress"):
        payload.pop(key, None)
    return payload


def _unique_id(paths, base):
    existing = {item.get("challenge_id") for item in machine.load_challenges(paths)["challenges"]}
    history_ids = {item.get("challenge_id") for item in machine.load_history(paths).get("completed") or []}
    return machine.unique_challenge_id(existing | history_ids, base)


def _template(catalog, template_id):
    template = _catalog(catalog)["templates"].get(str(template_id or ""))
    if not template:
        raise ChallengeValidationError([f"Vorlage '{template_id}' nicht gefunden."])
    return template


# --------------------------------------------------------------------------- API

def preview(paths, payload=None, template_id=None, overrides=None, now=None, tz_name=None, catalog=None):
    """Plain-text summary and validation without saving anything."""
    now = machine.to_utc(now)
    try:
        if template_id:
            payload = apply_overrides(template_payload(_template(catalog, template_id)), overrides, tz_name, now)
            payload.setdefault("challenge_id", f"{template_id}_vorschau")
        challenge, validation = _validated(paths, _creation_payload(payload))
    except ChallengeValidationError as exc:
        return {"valid": False, "errors": exc.errors, "warnings": [], "field_errors": exc.field_errors, "summary": "", "login_preview": "", "challenge": None}
    state = machine.load_reward_state(paths)
    login = "".join(part["text"] for part in machine.login_message_components(challenge, tz_name, state))
    return {
        "valid": validation["valid"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "field_errors": validation["field_errors"],
        "summary": summary_text(challenge, tz_name, state),
        "login_preview": login,
        "challenge": challenge,
    }


def create(paths, payload, now=None, tz_name=None):
    """Create a challenge from a full v2 payload (also used by import)."""
    payload = _creation_payload(payload)
    payload = apply_time_inputs(payload, payload, tz_name, now)
    for key in ("start", "start_local", "end_local", "duration_days", "duration_hours"):
        payload.pop(key, None)
    with machine.state_lock(paths):
        payload["challenge_id"] = _unique_id(paths, payload.get("challenge_id") or payload.get("name") or "challenge")
        challenge, validation = _validated(paths, payload)
        if not validation["valid"]:
            raise ChallengeValidationError(validation["errors"], validation["field_errors"])
        machine.save_challenge(paths, challenge, now)
        return machine.get_challenge_raw(paths, challenge["challenge_id"])


def create_from_template(paths, template_id, overrides=None, now=None, tz_name=None, catalog=None):
    now = machine.to_utc(now)
    template = _template(catalog, template_id)
    payload = apply_overrides(template_payload(template), overrides, tz_name, now)
    if not payload.get("challenge_id"):
        local_day = now.astimezone(machine.get_tz(tz_name)).strftime("%Y%m%d")
        payload["challenge_id"] = f"{template_id}_{local_day}"
    return create(paths, payload, now, tz_name)


def update(paths, challenge_id, changes, now=None, tz_name=None):
    """Update a challenge. Running ones: no start/winner-logic changes, objective progress is never dropped."""
    changes = copy.deepcopy(changes or {})
    with machine.state_lock(paths):
        current = machine.get_challenge_raw(paths, challenge_id)
        if not current:
            raise ChallengeValidationError(["Challenge nicht gefunden."])
        status = current.get("status")
        if status in {"completed", "cancelled"}:
            raise ChallengeValidationError(["Abgeschlossene Challenges können nicht geändert werden."])
        if status in {"active", "paused"}:
            blocked = sorted(key for key in ACTIVE_BLOCKED_KEYS if key in changes and changes[key] != current.get(key))
            if blocked:
                raise ChallengeValidationError([f"Bei laufender Challenge nicht änderbar: {', '.join(blocked)} (Start und Gewinnerlogik stehen fest)."])
        if "status" in changes and changes["status"] not in {"draft", "planned"}:
            raise ChallengeValidationError(["Status nur zwischen Entwurf und geplant wechseln; für Start, Pause und Ende die eigenen Funktionen nutzen."])
        payload = copy.deepcopy(current)
        for key, value in changes.items():
            if key in {"start", "start_local", "end_local", "duration_days", "duration_hours", "challenge_id"}:
                continue
            payload[key] = copy.deepcopy(value)
        try:
            payload = apply_time_inputs(payload, changes, tz_name, now)
        except ValueError as exc:
            raise ChallengeValidationError([f"Zeit: {exc}"]) from exc
        payload["challenge_id"] = challenge_id
        challenge, validation = _validated(paths, payload, previous=current)
        if not validation["valid"]:
            raise ChallengeValidationError(validation["errors"], validation["field_errors"])
        try:
            machine.save_challenge(paths, challenge, now)
        except ValueError as exc:
            raise ChallengeValidationError([str(exc)]) from exc
        return machine.get_challenge_raw(paths, challenge_id)


def duplicate(paths, challenge_id):
    with machine.state_lock(paths):
        saved = machine.duplicate_challenge(paths, challenge_id)
        changes = {"start_mode": "manual", "start_at": "", "package_id": ""}
        if saved.get("end_mode") == "duration":
            changes["end_at"] = ""
        return update(paths, saved["challenge_id"], changes)


def start(paths, challenge_id, now=None):
    machine.start_challenge(paths, challenge_id, now=now)
    return machine.get_challenge_raw(paths, challenge_id)


def pause(paths, challenge_id, now=None):
    return machine.pause_challenge(paths, challenge_id, now)


def resume(paths, challenge_id, now=None):
    return machine.resume_challenge(paths, challenge_id, now)


def end(paths, challenge_id, now=None):
    """End with winner evaluation (same path as the scheduler)."""
    current = machine.get_challenge_raw(paths, challenge_id)
    if not current:
        raise ValueError("Challenge nicht gefunden.")
    if current.get("status") not in {"active", "paused"}:
        raise ValueError("Nur laufende Challenges können beendet werden.")
    with machine.state_lock(paths):
        result = machine.finish_challenge(paths, challenge_id, now=now, reason="manual")
        if current.get("package_id") == "dauerrotation":
            machine.stop_rotation(paths)
        return result


def cancel(paths, challenge_id, now=None):
    """End without winners and without rewards."""
    current = machine.get_challenge_raw(paths, challenge_id)
    if not current:
        raise ValueError("Challenge nicht gefunden.")
    if current.get("status") not in {"active", "paused", "planned", "draft"}:
        raise ValueError("Challenge ist bereits beendet.")
    with machine.state_lock(paths):
        if current.get("package_id") == "dauerrotation":
            machine.stop_rotation(paths)
        return machine.cancel_challenge(paths, challenge_id, now)


def delete(paths, challenge_id, now=None):
    """Only drafts/planned/finished challenges; the history keeps every finished run."""
    return machine.delete_challenge(paths, challenge_id, allow_active=False, now=now)


def start_package(paths, package_id, overrides=None, start_local=None, now=None, tz_name=None, catalog=None):
    """Create all challenges of a package (validated together) and start them now or at start_local."""
    now = machine.to_utc(now)
    catalog = _catalog(catalog)
    package = catalog["packages"].get(str(package_id or ""))
    if not package:
        raise ChallengeValidationError([f"Paket '{package_id}' nicht gefunden."])
    overrides = dict(overrides or {})
    payloads = []
    errors = []
    for item in package["templates"]:
        template = catalog["templates"][item["template_id"]]
        merged = {**(item.get("overrides") or {}), **overrides}
        merged.setdefault("duration_seconds", duration_seconds(package["duration"]))
        if "duration_days" not in merged and "duration_hours" not in merged:
            merged["end_mode"] = "duration"
        if start_local:
            merged["start_local"] = start_local
        try:
            payload = _creation_payload(apply_overrides(template_payload(template), merged, tz_name, now))
        except ChallengeValidationError as exc:
            errors.extend(f"{template['name']}: {message}" for message in exc.errors)
            continue
        payload["package_id"] = package["id"]
        challenge, validation = _validated(paths, {**payload, "challenge_id": payload.get("challenge_id") or template["id"]})
        if not validation["valid"]:
            errors.extend(f"{template['name']}: {message}" for message in validation["errors"])
        payloads.append(payload)
    if errors:
        raise ChallengeValidationError(errors)
    if package_id == "dauerrotation":
        # A package snapshot makes future ticks independent of catalog changes.
        for payload in payloads:
            payload["duration_seconds"] = 7 * 86400
            payload["end_mode"] = "duration"
        start_at = machine.local_to_utc(start_local, tz_name) if start_local else now
        with machine.state_lock(paths):
            machine.configure_rotation(paths, payloads, start_at, now)
            ids = machine.queue_rotation_due(paths, now)
            for cid in ids:
                start(paths, cid, now)
            return [machine.get_challenge_raw(paths, cid) for cid in ids]
    created = []
    with machine.state_lock(paths):
        local_day = now.astimezone(machine.get_tz(tz_name)).strftime("%Y%m%d")
        for payload in payloads:
            payload.setdefault("challenge_id", f"{payload['template_id']}_{local_day}")
            payload.pop("start_local", None)
            saved = create(paths, payload, now, tz_name)
            if not start_local:
                machine.start_challenge(paths, saved["challenge_id"], now=now)
            created.append(machine.get_challenge_raw(paths, saved["challenge_id"]))
    return created


def export_json(paths, challenge_ids=None):
    """Configuration export without runtime fields, legacy block or status."""
    wanted = set(challenge_ids or [])
    items = []
    for challenge in machine.load_challenges(paths)["challenges"]:
        if wanted and challenge.get("challenge_id") not in wanted:
            continue
        payload = machine.strip_runtime(challenge)
        for key in ("status", "created_at", "updated_at", "legacy", "package_id"):
            payload.pop(key, None)
        for objective in payload.get("objectives") or []:
            objective.pop("target", None)
            objective.pop("legacy", None)
        items.append(payload)
    return json.dumps(
        {"format": EXPORT_FORMAT, "schema_version": machine.SCHEMA_VERSION, "exported_at": machine.now_iso(), "challenges": items},
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )


def import_json(paths, text, now=None, tz_name=None):
    """Import validated challenges as drafts with collision-free IDs; nothing starts automatically."""
    if isinstance(text, (bytes, bytearray)):
        if len(text) > IMPORT_MAX_BYTES:
            raise ChallengeValidationError(["Import ist zu groß (max. 1 MB)."])
        text = bytes(text).decode("utf-8", errors="replace")
    if len(str(text or "").encode("utf-8")) > IMPORT_MAX_BYTES:
        raise ChallengeValidationError(["Import ist zu groß (max. 1 MB)."])
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ChallengeValidationError([f"Import ist kein gültiges JSON: {exc}"]) from exc
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT or not isinstance(data.get("challenges"), list):
        raise ChallengeValidationError(["Import: unbekanntes Format (erwartet Export des Challenge-Systems)."])
    imported = []
    errors = []
    for index, raw in enumerate(data["challenges"][:100], start=1):
        if not isinstance(raw, dict):
            errors.append(f"Eintrag {index}: kein Objekt.")
            continue
        payload = machine.strip_runtime(raw)
        for key in ("status", "created_at", "updated_at", "legacy", "package_id"):
            payload.pop(key, None)
        payload["status"] = "draft"
        try:
            saved = create(paths, payload, now, tz_name)
        except ChallengeValidationError as exc:
            errors.append(f"Eintrag {index} ({rewards.safe_display(raw.get('name'), 40) or '-'}): {'; '.join(exc.errors)}")
            continue
        imported.append(saved["challenge_id"])
    return {"imported": imported, "errors": errors}


def list_grants(paths, status=None):
    """Reward journal for the admin view (status: pending|in_progress|done|failed|needs_review)."""
    return machine.list_grants(paths, status)


def retry_grant(paths, grant_id, confirm_review=False):
    """Queue a failed grant again (needs_review only with confirm_review=True, see machine.retry_grant)."""
    try:
        return machine.retry_grant(paths, grant_id, confirm_review)
    except ValueError as exc:
        raise ChallengeValidationError([str(exc)]) from exc


def list_status(paths, now=None, tz_name=None, ranking_limit=10):
    """Active, scheduled, planned and finished challenges with human units, ranking and remaining time."""
    return machine.status_summary(paths, now, tz_name, ranking_limit)


# --------------------------------------------------------------------------- five-field UI adapter

def data_paths(data_dir):
    return machine.data_paths(data_dir)


def rotation_status(paths, tz_name=None):
    rotation = machine.load_challenges(paths).get("weekly_rotation") or {}
    return {
        "enabled": bool(rotation.get("enabled")),
        "next_local": machine.format_local(rotation["next_at"], tz_name) if rotation.get("enabled") else "",
    }


def stop_rotation(paths):
    machine.stop_rotation(paths)


def _form_source(paths, source_id, catalog):
    if str(source_id).startswith("saved:"):
        current = machine.get_challenge_raw(paths, source_id[6:])
        if not current or current.get("status") not in {"draft", "planned"}:
            raise ChallengeValidationError(["Vorlage nicht gefunden."])
        result = machine.strip_runtime(current)
        result.pop("challenge_id", None)
        result.pop("package_id", None)
        result.update(status="planned", start_mode="manual", start_at="", end_at="")
        return result
    return template_payload(_template(catalog, source_id))


def form_model(paths, source_id="weitwanderer", tz_name=None, catalog=None):
    catalog = _catalog(catalog)
    source = _form_source(paths, source_id, catalog)
    normalized = machine.normalize_challenge(source)
    goals = [machine.display_objective(item) for item in normalized["objectives"]]
    pools = []
    for tid, template in catalog["templates"].items():
        pool = template_payload(template)["reward_pool"]
        pools.append({"id": tid, "text": "Reihum: " + " · ".join(rewards.describe_bundle(bundle) for bundle in pool["bundles"])})
    own_pool = source.get("reward_pool") or {}
    pools.insert(0, {"id": "source", "text": "Reihum: " + " · ".join(rewards.describe_bundle(bundle) for bundle in own_pool.get("bundles", []))})
    return {
        "source_id": source_id, "name": source["name"], "objectives": goals,
        "duration_days": normalized["duration_seconds"] / 86400,
        "exclude_ops": normalized["exclude_ops"], "reward_pools": pools,
    }


def _form_number(value):
    # HTML number controls submit a dot decimal, never German thousands separators.
    # Passing a number to the existing parser avoids interpreting 0.125 as 125.
    text = str(value or "").strip()
    if not re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
        return None
    return machine.parse_number(float(text))


def form_payload(paths, form, tz_name=None, catalog=None):
    """Only the five approved inputs. Units come from the source, never the browser.

    machine.to_internal/from_internal remain the only unit conversion rules.
    A multi-objective template has several inputs inside the single Ziel field.
    """
    catalog = _catalog(catalog)
    source_id = form.get("source_id") or "weitwanderer"
    source = _form_source(paths, source_id, catalog)
    model = form_model(paths, source_id, tz_name, catalog)
    objectives = []
    errors = []
    for index, objective in enumerate(model["objectives"]):
        value = _form_number(form.get(f"target_{index}"))
        unit = objective["target_unit"]
        limits = machine.UNITS[unit]
        if value is None or not limits["min"] <= value <= limits["max"] or value != round(value, limits["decimals"]):
            errors.append(f"Ziel {index + 1}: gültigen Wert in {unit} eingeben.")
        objectives.append({**objective, "target_value": value})
    days = _form_number(form.get("duration_days"))
    if days is None or not 1 / 1440 <= days <= 365:
        errors.append("Dauer: zwischen einer Minute und 365 Tagen eingeben.")
    if form.get("exclude_ops", "false") not in {"true", "false"}:
        errors.append("OPs ausschließen: ungültiger Wert.")
    reward_id = form.get("reward_id", "source")
    if reward_id == "source":
        pool = copy.deepcopy(source["reward_pool"])
    else:
        pool = template_payload(_template(catalog, reward_id))["reward_pool"]
    pool["selection"] = "round_robin"
    if errors:
        raise ChallengeValidationError(errors)
    source.update({
        "objectives": objectives, "duration_seconds": round(days * 86400),
        "end_mode": "duration", "end_at": "", "status": "planned",
        "reward_pool": pool, "exclude_ops": form.get("exclude_ops") == "true",
        "start_mode": "immediate", "start_at": "",
    })
    start_local = form.get("start_local", "").strip()
    if start_local and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", start_local):
        raise ChallengeValidationError(["Start: gültige lokale Zeit eingeben."])
    try:
        apply_time_inputs(source, {"start_local": start_local}, tz_name)
    except ValueError as exc:
        raise ChallengeValidationError([f"Start: {exc}"]) from exc
    normalized, validation = _validated(paths, source)
    if not validation["valid"]:
        raise ChallengeValidationError(validation["errors"], validation["field_errors"])
    return normalized


def preview_form(paths, form, now=None, tz_name=None):
    try:
        payload = form_payload(paths, form, tz_name)
    except ChallengeValidationError as exc:
        return {"valid": False, "errors": exc.errors, "login_preview": ""}
    return preview(paths, payload, now=now, tz_name=tz_name)


def submit_form(paths, form, action, now=None, tz_name=None):
    payload = form_payload(paths, form, tz_name)
    if action == "export":
        payload = machine.strip_runtime(payload)
        for key in ("status", "challenge_id", "created_at", "updated_at", "legacy", "package_id"):
            payload.pop(key, None)
        strip_internal_targets(payload)
        return json.dumps({"format": EXPORT_FORMAT, "schema_version": machine.SCHEMA_VERSION, "challenges": [payload]}, ensure_ascii=False, indent=2)
    if action == "save_template":
        payload.update(status="draft", start_mode="manual", start_at="")
    elif action != "launch":
        raise ChallengeValidationError(["Unbekannte Formularaktion."])
    # A duplicate is already a planned copy; submit that copy instead of leaving an orphan.
    source_id = form.get("source_id", "")
    with machine.state_lock(paths):
        current = machine.get_challenge_raw(paths, source_id[6:]) if source_id.startswith("saved:") else None
        if current and current.get("status") == "planned":
            saved = update(paths, current["challenge_id"], payload, now, tz_name)
        else:
            saved = create(paths, payload, now, tz_name)
    if action == "launch" and saved["start_mode"] == "immediate":
        saved = start(paths, saved["challenge_id"], now)
    return saved


def saved_templates(paths):
    return [
        {"id": "saved:" + item["challenge_id"], "name": item["name"],
         "category": item.get("category", "general"), "difficulty": item.get("difficulty", ""),
         "duration_text": machine.format_duration(item.get("duration_seconds", 0))}
        for item in machine.load_challenges(paths)["challenges"]
        if item.get("status") == "draft" or (item.get("status") == "planned" and item.get("start_mode") == "manual")
    ]

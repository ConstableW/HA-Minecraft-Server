#!/usr/bin/env python3
"""Challenge rewards: fixed command templates, strict validation, idempotent journal.

No free-form commands exist here. Every server command is built from a fixed
template; player targets, items, particles, numbers and texts are validated
before they are inserted. Texts only ever reach the server JSON-encoded
(tellraw / scoreboard number format).
"""
import copy
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone


SCHEMA_VERSION = 2
PLAYER_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TITLE_RE = re.compile(r"^[0-9A-Za-zÄÖÜäöüß _.:+#/!?&-]{1,32}$")
NAMESPACED_RE = re.compile(r"^[a-z0-9_.-]+:[a-z0-9_./-]+$")

ITEM_MAX_AMOUNT = 64
XP_MAX_LEVELS = 100
PERK_MAX_DAYS = 30
TRAIL_MAX_DAYS = 30
ANNOUNCEMENT_MAX_LEN = 200
MAX_GRANT_ATTEMPTS = 10

# Whitelisted give items (id -> German display name).
ITEMS = {
    "minecraft:diamond": "Diamant",
    "minecraft:emerald": "Smaragd",
    "minecraft:gold_ingot": "Goldbarren",
    "minecraft:iron_ingot": "Eisenbarren",
    "minecraft:netherite_scrap": "Netheritplatten",
    "minecraft:lapis_lazuli": "Lapislazuli",
    "minecraft:redstone": "Redstone",
    "minecraft:coal": "Kohle",
    "minecraft:golden_apple": "Goldener Apfel",
    "minecraft:golden_carrot": "Goldene Karotte",
    "minecraft:cooked_beef": "Steak",
    "minecraft:bread": "Brot",
    "minecraft:cake": "Kuchen",
    "minecraft:cookie": "Keks",
    "minecraft:experience_bottle": "Erfahrungsfläschchen",
    "minecraft:ender_pearl": "Enderperle",
    "minecraft:firework_rocket": "Feuerwerksrakete",
    "minecraft:name_tag": "Namensschild",
    "minecraft:saddle": "Sattel",
    "minecraft:lead": "Leine",
    "minecraft:book": "Buch",
    "minecraft:bookshelf": "Bücherregal",
    "minecraft:torch": "Fackel",
    "minecraft:oak_log": "Eichenstamm",
    "minecraft:arrow": "Pfeil",
    "minecraft:shulker_shell": "Shulkerschale",
    "minecraft:totem_of_undying": "Totem der Unsterblichkeit",
    "minecraft:diamond_pickaxe": "Diamantspitzhacke",
    "minecraft:diamond_sword": "Diamantschwert",
}

# Whitelisted particles without extra parameters (id -> German display name).
PARTICLES = {
    "minecraft:flame": "Flammen",
    "minecraft:heart": "Herzen",
    "minecraft:happy_villager": "Grüne Funken",
    "minecraft:end_rod": "Endstab-Funken",
    "minecraft:soul_fire_flame": "Seelenflammen",
    "minecraft:note": "Noten",
    "minecraft:cherry_leaves": "Kirschblüten",
    "minecraft:totem_of_undying": "Totem-Funken",
    "minecraft:glow": "Leuchten",
    "minecraft:enchant": "Zauberzeichen",
    "minecraft:crit": "Kritische Treffer",
}

# Temporary perks are LuckPerms groups with a fixed, optional permission.
PERKS = {
    "fly": {"group": "challenge_fly", "permission": "essentials.fly", "label": "Fliegen"},
    "winner_group": {"group": "challenge_winner", "permission": "", "label": "Gewinner-Gruppe"},
}

REWARD_TYPES = {
    "item": "Item",
    "xp_levels": "XP-Level",
    "temp_perk": "Zeitlicher Vorteil",
    "title": "Titel",
    "particle_trail": "Partikelspur",
    "announcement": "Ankündigung",
}
# Old types are never executed again; migration keeps them as unsupported.
UNSUPPORTED_TYPES = {
    "command_template",
    "economy",
    "recipe",
    "experience",
    "temporary_permission",
    "prefix",
    "sound",
    "firework",
    "message",
}
ONLINE_REQUIRED_TYPES = {"item", "xp_levels", "title"}
DEFAULT_ANNOUNCEMENT = "{winner} hat die Challenge „{challenge}“ gewonnen!"


# --------------------------------------------------------------------------- helpers

def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    value = str(text or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def strict_int(value):
    """Integer from int/str/float without silent truncation; None if not an integer."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value if value is not None else "").strip()
    if re.fullmatch(r"-?\d{1,12}", text):
        return int(text)
    return None


def has_forbidden_chars(text):
    """Line breaks, control/format characters and Minecraft § codes are never allowed."""
    for char in str(text):
        if char == "§" or unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"}:
            return True
    return False


def safe_display(text, limit=48):
    """Text for inclusion into JSON components: drop forbidden characters, cap length."""
    cleaned = "".join(ch for ch in str(text or "") if not has_forbidden_chars(ch))
    return cleaned.strip()[:limit]


def json_text(component):
    return json.dumps(component, ensure_ascii=False, separators=(",", ":"))


def normalize_namespaced(value):
    text = str(value or "").strip().lower()
    if text and ":" not in text:
        text = f"minecraft:{text}"
    return text


def format_number(value):
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.2f}".rstrip("0").rstrip(".").replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{int(value):,}".replace(",", ".")


def game_target(name="", uuid=""):
    """Target for in-game commands: valid player name first, else canonical UUID."""
    name = str(name or "").strip()
    uuid = str(uuid or "").strip().lower()
    if PLAYER_NAME_RE.fullmatch(name):
        return name
    if UUID_RE.fullmatch(uuid):
        return uuid
    raise ValueError("Ungültiger Spielername oder UUID.")


def lp_target(name="", uuid=""):
    """Target for LuckPerms: canonical UUID first (stable across renames), else name."""
    name = str(name or "").strip()
    uuid = str(uuid or "").strip().lower()
    if UUID_RE.fullmatch(uuid):
        return uuid
    if PLAYER_NAME_RE.fullmatch(name):
        return name
    raise ValueError("Ungültiger Spielername oder UUID.")


def safe_scoreboard_team(value):
    base = re.sub(r"[^a-z0-9_]+", "_", str(value or "").strip().lower()).strip("_") or "title"
    digest = hashlib.sha1(str(value or "").encode("utf-8")).hexdigest()[:6]
    return f"ha_t_{base[:8]}_{digest}"[:16]


def command_quoted(text):
    return '"' + str(text or "").replace("\\", "\\\\").replace('"', '\\"') + '"'


def title_display_commands(game_name, lp_name, title, objective="haTitle"):
    """Visible below-name title; same command set the add-on used before."""
    commands = []
    team = safe_scoreboard_team(title)
    if lp_name:
        commands.append(f"lp user {lp_name} meta clear prefix")
        commands.append(f"lp user {lp_name} meta clear suffix")
        commands.append(f"lp user {lp_name} meta unset challenge_title")
    if game_name or lp_name:
        commands.append(f"team leave {game_name or lp_name}")
        commands.append(f"team remove {team}")
    if game_name:
        commands.append(f"tab player {game_name} tagprefix {command_quoted('')}")
        commands.append(f"tab player {game_name} tagsuffix {command_quoted('')}")
        commands.append("tab reload")
        commands.append(f"scoreboard objectives add {objective} dummy {json_text({'text': '', 'color': 'gold'})}")
        commands.append(f"scoreboard objectives modify {objective} numberformat blank")
        commands.append(f"scoreboard objectives setdisplay below_name {objective}")
        commands.append(f"scoreboard players set {game_name} {objective} 0")
        commands.append(
            f"scoreboard players display numberformat {game_name} {objective} fixed {json_text({'text': str(title), 'color': 'gold'})}"
        )
    return commands


def lp_duration(seconds):
    seconds = max(60, int(seconds))
    return f"{seconds // 86400}d" if seconds % 86400 == 0 else f"{seconds}s"


# --------------------------------------------------------------------------- reward model

def normalize_reward(raw):
    raw = raw if isinstance(raw, dict) else {}
    reward_type = str(raw.get("type") or "").strip()
    if reward_type == "item":
        amount = strict_int(raw.get("amount", 1))
        return {"type": "item", "item": normalize_namespaced(raw.get("item")), "amount": amount if amount is not None else raw.get("amount")}
    if reward_type == "xp_levels":
        levels = strict_int(raw.get("levels"))
        return {"type": "xp_levels", "levels": levels if levels is not None else raw.get("levels")}
    if reward_type == "temp_perk":
        days = strict_int(raw.get("days"))
        return {"type": "temp_perk", "perk": str(raw.get("perk") or "").strip(), "days": days if days is not None else raw.get("days")}
    if reward_type == "title":
        return {"type": "title", "title": str(raw.get("title") or "").strip()}
    if reward_type == "particle_trail":
        days = strict_int(raw.get("days"))
        return {"type": "particle_trail", "particle": normalize_namespaced(raw.get("particle")), "days": days if days is not None else raw.get("days")}
    if reward_type == "announcement":
        return {"type": "announcement", "text": str(raw.get("text") or DEFAULT_ANNOUNCEMENT).strip()}
    unsupported = copy.deepcopy(raw)
    unsupported["unsupported"] = True
    return unsupported


def in_range(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def validate_reward(reward, label="Belohnung"):
    reward = reward if isinstance(reward, dict) else {}
    reward_type = str(reward.get("type") or "")
    if reward_type in UNSUPPORTED_TYPES:
        return [f"{label}: Typ '{reward_type}' wird nicht mehr unterstützt (keine freien Befehle)."]
    if reward_type not in REWARD_TYPES:
        allowed = ", ".join(REWARD_TYPES.values())
        return [f"{label}: Typ '{reward_type or '-'}' ist unbekannt (erlaubt: {allowed})."]
    errors = []
    if reward_type == "item":
        if reward.get("item") not in ITEMS:
            errors.append(f"{label}: Item '{reward.get('item') or '-'}' ist nicht in der Item-Liste erlaubt.")
        if not in_range(reward.get("amount"), 1, ITEM_MAX_AMOUNT):
            errors.append(f"{label}: Menge muss zwischen 1 und {ITEM_MAX_AMOUNT} liegen.")
    elif reward_type == "xp_levels":
        if not in_range(reward.get("levels"), 1, XP_MAX_LEVELS):
            errors.append(f"{label}: XP-Level müssen zwischen 1 und {XP_MAX_LEVELS} liegen.")
    elif reward_type == "temp_perk":
        if reward.get("perk") not in PERKS:
            errors.append(f"{label}: Vorteil '{reward.get('perk') or '-'}' ist unbekannt (erlaubt: {', '.join(sorted(PERKS))}).")
        if not in_range(reward.get("days"), 1, PERK_MAX_DAYS):
            errors.append(f"{label}: Dauer muss zwischen 1 und {PERK_MAX_DAYS} Tagen liegen.")
    elif reward_type == "title":
        title = str(reward.get("title") or "")
        if has_forbidden_chars(title) or not TITLE_RE.fullmatch(title):
            errors.append(f"{label}: Titel muss 1 bis 32 Zeichen lang sein (Buchstaben, Ziffern, Leerzeichen, . : + # / ! ? & - _).")
    elif reward_type == "particle_trail":
        if reward.get("particle") not in PARTICLES:
            errors.append(f"{label}: Partikel '{reward.get('particle') or '-'}' ist nicht in der Partikel-Liste erlaubt.")
        if not in_range(reward.get("days"), 1, TRAIL_MAX_DAYS):
            errors.append(f"{label}: Dauer muss zwischen 1 und {TRAIL_MAX_DAYS} Tagen liegen.")
    elif reward_type == "announcement":
        text = str(reward.get("text") or "")
        if not text or len(text) > ANNOUNCEMENT_MAX_LEN or has_forbidden_chars(text):
            errors.append(f"{label}: Ankündigung muss 1 bis {ANNOUNCEMENT_MAX_LEN} Zeichen lang sein, ohne Zeilenumbrüche, Steuerzeichen oder §.")
    return errors


def describe_reward(reward):
    reward_type = reward.get("type")
    if reward_type == "item":
        return f"{reward.get('amount')}× {ITEMS.get(reward.get('item'), reward.get('item'))}"
    if reward_type == "xp_levels":
        return f"{reward.get('levels')} XP-Level"
    if reward_type == "temp_perk":
        perk = PERKS.get(reward.get("perk"), {})
        days = reward.get("days")
        return f"{perk.get('label', reward.get('perk'))} für {days} {'Tag' if days == 1 else 'Tage'}"
    if reward_type == "title":
        return f"Titel „{reward.get('title')}“"
    if reward_type == "particle_trail":
        days = reward.get("days")
        return f"Partikelspur {PARTICLES.get(reward.get('particle'), reward.get('particle'))} für {days} {'Tag' if days == 1 else 'Tage'}"
    if reward_type == "announcement":
        return "Server-Ankündigung"
    return f"nicht unterstützt ({reward_type})"


def normalize_pool(raw):
    """Reward pool: {"selection": fixed|round_robin, "rotation_key": str, "bundles": [[reward, ...], ...]}."""
    raw = raw if isinstance(raw, dict) else {}
    bundles = []
    for bundle in raw.get("bundles") or []:
        if isinstance(bundle, dict):
            bundle = [bundle]
        if isinstance(bundle, list):
            bundles.append([normalize_reward(item) for item in bundle if isinstance(item, dict)])
    selection = str(raw.get("selection") or "fixed").strip()
    return {
        "selection": selection,
        "rotation_key": re.sub(r"[^a-z0-9_]+", "_", str(raw.get("rotation_key") or "").strip().lower()).strip("_"),
        "bundles": [bundle for bundle in bundles if bundle],
    }


def validate_pool(pool):
    errors = []
    if pool.get("selection") not in {"fixed", "round_robin"}:
        errors.append("Belohnung: Auswahl muss 'fixed' (immer dieselbe) oder 'round_robin' (reihum) sein.")
    if len(pool.get("bundles") or []) > 12:
        errors.append("Belohnung: höchstens 12 Belohnungspakete im Pool.")
    for b_index, bundle in enumerate(pool.get("bundles") or [], start=1):
        if len(bundle) > 8:
            errors.append(f"Belohnungspaket {b_index}: höchstens 8 Belohnungen.")
        for r_index, reward in enumerate(bundle, start=1):
            errors.extend(validate_reward(reward, f"Belohnung {b_index}.{r_index}"))
    return errors


def describe_bundle(bundle):
    return ", ".join(describe_reward(reward) for reward in bundle if reward.get("type") != "announcement") or "Ankündigung"


# --------------------------------------------------------------------------- commands

def grant_commands(reward, player=None, context=None, perk_seconds=None):
    """Commands for one validated reward. Raises ValueError on any invalid parameter."""
    errors = validate_reward(reward)
    if errors:
        raise ValueError("; ".join(errors))
    player = player or {}
    context = context or {}
    reward_type = reward["type"]
    if reward_type == "announcement":
        text = render_announcement(reward["text"], context.get("challenge_name"), context.get("winner_names") or [])
        return [f"tellraw @a {json_text([{'text': '[Challenge] ', 'color': 'gold'}, {'text': text, 'color': 'yellow'}])}"]
    if reward_type == "item":
        return [f"give {game_target(player.get('name'), player.get('uuid'))} {reward['item']} {reward['amount']}"]
    if reward_type == "xp_levels":
        return [f"xp add {game_target(player.get('name'), player.get('uuid'))} {reward['levels']} levels"]
    if reward_type == "temp_perk":
        perk = PERKS[reward["perk"]]
        target = lp_target(player.get("name"), player.get("uuid"))
        seconds = int(perk_seconds if perk_seconds is not None else reward["days"] * 86400)
        commands = [f"lp creategroup {perk['group']}"]
        if perk["permission"]:
            commands.append(f"lp group {perk['group']} permission set {perk['permission']} true")
        commands.append(f"lp user {target} parent addtemp {perk['group']} {lp_duration(seconds)} replace")
        return commands
    if reward_type == "title":
        lp_name = lp_target(player.get("name"), player.get("uuid"))
        name = str(player.get("name") or "")
        game_name = name if PLAYER_NAME_RE.fullmatch(name) else ""
        return title_display_commands(game_name, lp_name, reward["title"])
    if reward_type == "particle_trail":
        game_target(player.get("name"), player.get("uuid"))
        return []
    raise ValueError("Belohnungstyp nicht unterstützt.")


def render_announcement(text, challenge_name, winner_names):
    winners = ", ".join(safe_display(name, 24) for name in winner_names if safe_display(name, 24)) or "niemand"
    rendered = str(text).replace("{challenge}", safe_display(challenge_name, 48)).replace("{winner}", winners)
    return safe_display(rendered, ANNOUNCEMENT_MAX_LEN + 120)


def trail_emit_command(particle, target):
    if particle not in PARTICLES:
        raise ValueError("Partikel nicht erlaubt.")
    return f"execute as {game_target(target.get('name'), target.get('uuid'))} at @s run particle {particle} ~ ~0.2 ~ 0.3 0.1 0.3 0.01 8"


def perk_removal_command(perk_id, target_value):
    perk = PERKS[perk_id]
    if not (UUID_RE.fullmatch(str(target_value)) or PLAYER_NAME_RE.fullmatch(str(target_value))):
        raise ValueError("Ungültiges LuckPerms-Ziel.")
    return f"lp user {target_value} parent removetemp {perk['group']}"


class RconUnavailable(Exception):
    """The command certainly did not reach the server (no connection, rcon-cli missing, login refused)."""


class RconAmbiguous(Exception):
    """The command may or may not have been executed (timeout, connection lost after sending)."""


TRANSPORT_PATTERNS = ("dial tcp", "connection refused", "failed to connect", "unable to connect", "no route to host", "authentication failed", "invalid password")
AMBIGUOUS_PATTERNS = ("i/o timeout", "timed out", "connection reset", "broken pipe", "eof")


def classify_rcon_error(output):
    """'transport' (not delivered), 'ambiguous' (maybe delivered) or '' for ordinary command failures."""
    text = str(output or "").lower()
    if any(pattern in text for pattern in TRANSPORT_PATTERNS):
        return "transport"
    if any(pattern in text for pattern in AMBIGUOUS_PATTERNS):
        return "ambiguous"
    return ""


def run_command_ex(executor, command):
    """(ok, output, kind) with kind '' | 'transport' | 'ambiguous'. Commands with line breaks never leave."""
    if "\n" in command or "\r" in command:
        return False, "Befehl mit Zeilenumbruch verweigert.", ""
    try:
        result = executor(command)
    except RconUnavailable as exc:
        return False, str(exc) or "RCON nicht erreichbar.", "transport"
    except RconAmbiguous as exc:
        return False, str(exc) or "Ausgang unklar (Zeitüberschreitung).", "ambiguous"
    except Exception as exc:  # other executor failures are retried later
        return False, str(exc), ""
    if isinstance(result, tuple):
        return bool(result[0]), str(result[1] if len(result) > 1 else ""), ""
    return bool(result), "", ""


def run_command(executor, command):
    """Executor returns bool or (bool, output). Commands with line breaks never leave."""
    ok, output, _kind = run_command_ex(executor, command)
    return ok, output


# --------------------------------------------------------------------------- journal

def empty_state():
    return {"schema_version": SCHEMA_VERSION, "grants": {}, "rotation": {}, "selections": {}, "perks": {}, "trails": {}, "meta": {}}


def normalize_state(data):
    state = data if isinstance(data, dict) else {}
    base = empty_state()
    for key, default in base.items():
        if key == "schema_version":
            continue
        if not isinstance(state.get(key), type(default)):
            state[key] = default
    state["schema_version"] = SCHEMA_VERSION
    return state


def choose_bundle(state, challenge):
    """Reserve the reward bundle of a challenge (normally when it starts); idempotent per challenge.

    round_robin: the counter of the rotation key advances once per reservation. A reserved
    index is stable, so announcements and the final grants always name the same bundle.
    """
    challenge_id = str(challenge.get("challenge_id") or "")
    pool = challenge.get("reward_pool") or {}
    bundles = pool.get("bundles") or []
    selection = state["selections"].get(challenge_id)
    if isinstance(selection, dict) and "bundle_index" in selection:
        index = selection["bundle_index"]
        if index is None and not bundles:
            return None
        if isinstance(index, int):
            if not bundles:
                return None
            if index >= len(bundles):  # pool was shortened while running
                selection["bundle_index"] = index = 0
            return index
        # reserved while the pool was still empty: choose now that bundles exist
    if not bundles:
        state["selections"][challenge_id] = {"bundle_index": None}
        return None
    index = 0
    key = ""
    counter = None
    if pool.get("selection") == "round_robin":
        key = pool.get("rotation_key") or challenge.get("template_id") or challenge_id
        counter = int(state["rotation"].get(key) or 0)
        index = counter % len(bundles)
        state["rotation"][key] = counter + 1
    state["selections"][challenge_id] = {"bundle_index": index, "rotation_key": key, "counter": counter}
    return index


def reserved_index(state, challenge):
    """Reserved bundle index (int) or None; never changes the state."""
    selection = (state or {}).get("selections", {}).get(str(challenge.get("challenge_id") or ""))
    bundles = (challenge.get("reward_pool") or {}).get("bundles") or []
    index = selection.get("bundle_index") if isinstance(selection, dict) else None
    if isinstance(index, int) and not isinstance(index, bool) and bundles:
        return index if index < len(bundles) else 0
    return None


def release_bundle(state, challenge_id):
    """Give the reservation back (challenge cancelled/deleted/ended without winner, nothing was granted).

    The rotation counter is only reset if nobody advanced it since, so no package is skipped for nothing.
    """
    challenge_id = str(challenge_id or "")
    if any(grant.get("challenge_id") == challenge_id for grant in state["grants"].values()):
        return False
    selection = state["selections"].pop(challenge_id, None)
    if not isinstance(selection, dict):
        return False
    key = selection.get("rotation_key")
    counter = selection.get("counter")
    if key and isinstance(counter, int) and int(state["rotation"].get(key) or 0) == counter + 1:
        state["rotation"][key] = counter
    return True


def selected_bundle(state, challenge):
    selection = state["selections"].get(str(challenge.get("challenge_id") or "")) or {}
    index = selection.get("bundle_index")
    bundles = (challenge.get("reward_pool") or {}).get("bundles") or []
    if index is None or not isinstance(index, int) or index >= len(bundles):
        return []
    return bundles[index]


def queue_grants(state, challenge, winners, now):
    """Create pending grants for every winner; existing grant ids are never re-created."""
    challenge_id = str(challenge.get("challenge_id") or "")
    index = choose_bundle(state, challenge)
    if index is None or not winners:
        return []
    bundle = selected_bundle(state, challenge)
    created = []
    winner_names = [str(item.get("display_name") or item.get("name") or item.get("profile_id")) for item in winners]
    for r_index, reward in enumerate(bundle):
        if validate_reward(reward):
            continue
        targets = [None] if reward["type"] == "announcement" else winners
        for winner in targets:
            profile_id = "" if winner is None else str(winner.get("profile_id") or "")
            grant_id = f"{challenge_id}|announcement|{index}|{r_index}" if winner is None else f"{challenge_id}|{profile_id}|{index}|{r_index}"
            if grant_id in state["grants"]:
                continue
            state["grants"][grant_id] = {
                "grant_id": grant_id,
                "challenge_id": challenge_id,
                "challenge_name": str(challenge.get("name") or challenge_id),
                "profile_id": profile_id,
                "winner_names": winner_names if winner is None else [],
                "reward": copy.deepcopy(reward),
                "status": "pending",
                "created_at": iso(now),
                "attempts": 0,
                "last_error": "",
                "done_at": "",
            }
            created.append(grant_id)
    return created


def process_grants(state, now, executor, resolve_player, persist=None):
    """Deliver pending grants. resolve_player(profile_id) -> {name, uuid, online} or None.

    A grant is set to in_progress and persisted before its commands run. If the
    process dies in between, the next run sees in_progress and parks the grant as
    needs_review instead of running it a second time (no double delivery).

    Transport errors (RCON unreachable, nothing was sent) never count as an attempt: the grant
    stays pending and the run stops. A timeout whose outcome is unclear parks item/XP grants as
    needs_review (a retry could deliver twice). Title commands run one by one, best effort.
    """
    persist = persist or (lambda: None)
    results = {"delivered": [], "waiting": [], "failed": [], "review": [], "partial": [], "transport_error": ""}
    for grant_id in sorted(state["grants"], key=lambda key: (state["grants"][key].get("created_at") or "", key)):
        grant = state["grants"][grant_id]
        if grant.get("status") == "in_progress":
            grant["status"] = "needs_review"
            grant["last_error"] = "Unterbrochen während der Vergabe; bitte manuell prüfen."
            results["review"].append(grant_id)
            persist()
            continue
        if grant.get("status") != "pending":
            continue
        if executor is None:
            results["waiting"].append(grant_id)
            continue
        reward = grant.get("reward") or {}
        player = {}
        if reward.get("type") != "announcement":
            player = resolve_player(grant.get("profile_id")) or {}
            if not player:
                grant["last_error"] = "Profil oder Account nicht gefunden."
                results["waiting"].append(grant_id)
                continue
            if reward.get("type") in ONLINE_REQUIRED_TYPES and not player.get("online"):
                grant["waiting_for_login"] = True
                results["waiting"].append(grant_id)
                continue
        perk_seconds = None
        perk_key = ""
        if reward.get("type") == "temp_perk":
            perk_key = f"{grant.get('profile_id')}|{reward.get('perk')}"
            current = state["perks"].get(perk_key) or {}
            current_expiry = parse_iso(current.get("expires_at")) if current.get("status") == "active" else None
            base = current_expiry if current_expiry and current_expiry > now else now
            new_expiry = base + timedelta(days=int(reward.get("days") or 0))
            perk_seconds = int((new_expiry - now).total_seconds())
        try:
            commands = grant_commands(reward, player, {"challenge_name": grant.get("challenge_name"), "winner_names": grant.get("winner_names") or []}, perk_seconds)
        except ValueError as exc:
            grant["status"] = "failed"
            grant["last_error"] = str(exc)
            results["failed"].append(grant_id)
            persist()
            continue
        grant["status"] = "in_progress"
        grant["attempts"] = int(grant.get("attempts") or 0) + 1
        persist()
        error = ""
        kind = ""
        failures = []
        succeeded = 0
        best_effort = reward.get("type") == "title"
        required = [command for command in commands if command.startswith("scoreboard ")] if best_effort else []
        for command in commands:
            step_ok, step_error, kind = run_command_ex(executor, command)
            if kind:
                error = step_error
                break
            if step_ok:
                succeeded += 1
                continue
            failures.append((command, step_error or "Befehl fehlgeschlagen."))
            if not best_effort:
                break
        if kind == "transport":
            # Nothing reached the server: not an attempt, no failure; try again when RCON is back.
            grant["status"] = "pending"
            grant["attempts"] = max(0, int(grant.get("attempts") or 1) - 1)
            grant["last_error"] = f"RCON nicht erreichbar: {error}"[:300]
            results["transport_error"] = grant["last_error"]
            results["waiting"].append(grant_id)
            persist()
            return results
        if kind == "ambiguous" and reward.get("type") in {"item", "xp_levels"}:
            grant["status"] = "needs_review"
            grant["last_error"] = f"Ausgang unklar ({error or 'Zeitüberschreitung'}); bitte prüfen, ob die Vergabe angekommen ist."[:300]
            results["review"].append(grant_id)
            persist()
            continue
        if kind:  # ambiguous outcome of a non-critical reward: counts as an ordinary failed attempt
            ok = False
            error = error or "Zeitüberschreitung."
        elif best_effort:
            failed_required = [item for item in failures if item[0] in required]
            ok = (not failed_required) if required else (succeeded > 0)
            if ok and failures:
                grant["partial_errors"] = [f"{' '.join(command.split(' ')[:2])}: {message}"[:200] for command, message in failures[:10]]
                results["partial"].append(grant_id)
            else:
                grant.pop("partial_errors", None)
            if not ok:
                error = "; ".join(message for _command, message in failures[:3])
        else:
            ok = not failures
            if not ok:
                error = "; ".join(message for _command, message in failures[:3])
        if ok:
            grant["status"] = "done"
            grant["done_at"] = iso(now)
            grant["last_error"] = ("Teilerfolg: " + "; ".join(grant["partial_errors"]))[:300] if grant.get("partial_errors") else ""
            grant.pop("waiting_for_login", None)
            if reward.get("type") == "temp_perk":
                state["perks"][perk_key] = {
                    "profile_id": grant.get("profile_id"),
                    "perk": reward.get("perk"),
                    "lp_target": lp_target(player.get("name"), player.get("uuid")),
                    "expires_at": iso(now + timedelta(seconds=perk_seconds)),
                    "status": "active",
                }
            if reward.get("type") == "particle_trail":
                trail_key = f"{grant.get('profile_id')}|{reward.get('particle')}"
                current = state["trails"].get(trail_key) or {}
                current_expiry = parse_iso(current.get("expires_at"))
                base = current_expiry if current_expiry and current_expiry > now else now
                state["trails"][trail_key] = {
                    "profile_id": grant.get("profile_id"),
                    "particle": reward.get("particle"),
                    "expires_at": iso(base + timedelta(days=int(reward.get("days") or 0))),
                    "status": "active",
                }
            results["delivered"].append(grant_id)
        else:
            grant["status"] = "failed" if grant["attempts"] >= MAX_GRANT_ATTEMPTS else "pending"
            grant["last_error"] = error or "Befehl fehlgeschlagen."
            (results["failed"] if grant["status"] == "failed" else results["waiting"]).append(grant_id)
        persist()
    return results


def expire_perks(state, now, executor):
    """Remove expired temporary perks explicitly (LuckPerms expiry is the first line, this the safety net)."""
    removed = []
    for key, perk in state["perks"].items():
        if perk.get("status") != "active":
            continue
        expiry = parse_iso(perk.get("expires_at"))
        if not expiry or expiry > now:
            continue
        if executor is None:
            continue
        try:
            command = perk_removal_command(perk.get("perk"), perk.get("lp_target"))
        except (KeyError, ValueError) as exc:
            perk["status"] = "failed"
            perk["last_error"] = str(exc)
            continue
        ok, error = run_command(executor, command)
        if ok:
            perk["status"] = "expired"
            perk["expired_at"] = iso(now)
            removed.append(key)
        else:
            perk["last_error"] = error or "Befehl fehlgeschlagen."
    for trail in state["trails"].values():
        expiry = parse_iso(trail.get("expires_at"))
        if trail.get("status") == "active" and expiry and expiry <= now:
            trail["status"] = "expired"
    return removed


def trail_commands(state, now, resolve_player):
    commands = []
    for trail in state["trails"].values():
        expiry = parse_iso(trail.get("expires_at"))
        if trail.get("status") != "active" or not expiry or expiry <= now:
            continue
        player = resolve_player(trail.get("profile_id")) or {}
        if not player.get("online"):
            continue
        try:
            commands.append(trail_emit_command(trail.get("particle"), player))
        except ValueError:
            continue
    return commands

# Challenge-System (Teil 1 Kern, Teil 2 Katalog)

Stand: 28.11.2026. Kein Commit. **Linux/Live ungetestet** (kein Server in der Entwicklungsumgebung; alle
Tests laufen mit eingespeistem RCON-Ausführer und Dateien).

## Überblick

Mehrere Challenges laufen parallel. Spieler nehmen automatisch teil (auch wer später dazukommt, mit
Ausgangswert). Der Scheduler (`challenge_machine.scheduler_tick`, alle 10 s aus `ha-minecraft`) startet und
beendet nach Zeitplan, zählt Fortschritt aus den Vanilla-Statistiken, vergibt Belohnungen über ein Journal
und schickt beim Login eine Meldung. Es gibt **keine freien Befehle**.

Module unter `minecraft-java/rootfs/usr/local/lib/ha-minecraft/`:

| Datei | Aufgabe |
|---|---|
| `challenge_machine.py` | Datenmodell, Metriken, Scheduler, Abschluss, Migration, Kompat-Hüllen für die alte UI |
| `challenge_rewards.py` | Belohnungstypen, Whitelists, Journal, Rotation, Perk-Ablauf, Partikelspur |
| `challenge_api.py` | Reine Funktionen für die spätere UI (kein HTML, kein HTTP) |
| `challenges_catalog.json` + `.schema.json` | 24 Vorlagen und 4 Pakete, Schema |
| `challenge_bridge.py` | `/challenge` im Spiel |

Die alte UI (`plugin_browser.py`) bleibt unverändert sichtbar; ihr Handler wurde nur repariert (siehe unten).

## Datenmodell (schema_version 2)

Ordner `/media/minecraft-java/challenges/`, alle Dateien tragen `schema_version: 2`.

- `challenge-definitions.json` – Challenge: `challenge_id, name, description, category, icon, difficulty,
  template_id, package_id, status (draft|planned|active|paused|completed|cancelled), exclude_ops,
  excluded_profiles, start_mode (manual|immediate|scheduled), start_at, end_mode
  (manual|scheduled|duration|first_completion), end_at, duration_seconds,
  objectives[{id, name, metric, material, target_value, target_unit, target, world_scope}], winner_mode,
  ranking_objective_id, reward_pool{selection, rotation_key, bundles}, login_text`. Laufzeitfelder:
  `started_at, paused_at, resumed_at, completed_at, cancelled_at, end_reason, winner_profile_id(s),
  reward_bundle_index, last_error`.
- `challenge-progress.json` – Fortschritt je Challenge und Profil, Statistik-Ausgangswerte, Login-Merker.
- `challenge-rewards.json` – Journal (`grants`), Rotationszähler (`rotation`), **Reservierungen**
  (`selections`), Perks, Spuren, `meta` (z. B. `rcon_down_since`).
- `challenge-titles.json`, `challenge-history.json` – Titel und abgeschlossene Läufe.

Gewinnerlogik: `first_completion` (wer alle Ziele zuerst erreicht), `highest_value_at_end` (höchster Wert bei
Ende, Gleichstand: wer ihn früher erreicht hat; bei Wert 0 niemand), `individual_completion` (alle, die die Ziele
erreichen). Fortschritt wird intern roh gespeichert (cm, Ticks, Zehntel-HP), Ziele und Anzeigen in
menschlichen Einheiten.

## Metriken

Nur Metriken, die Vanilla (`stats/<uuid>.json`) wirklich zählt. Die Statistik wird beim Autosave (ca. alle
5 Minuten) und beim Logout geschrieben – Fortschritt kommt verzögert.

| id | Zählt | Einheit |
|---|---|---|
| `blocks_mined` | `minecraft:mined` je Block | Stück |
| `blocks_placed` | `minecraft:used` je Item (gesetzte Blöcke, Fackeln, Setzlinge – jede Benutzung) | Stück |
| `items_crafted` / `items_picked_up` | `crafted` / `picked_up` je Item | Stück |
| `mobs_killed` | `killed` je Mob | Stück |
| `mob_kills`, `player_kills`, `deaths` | Gesamtzähler | Stück |
| `play_time` | `play_time` (+ `play_one_minute`), zählt Leerlauf mit | h / min / s |
| `distance_total` | alle `*_one_cm` | m / km |
| `on_foot` | gehen + sprinten + schleichen | m / km |
| `walk, sprint, swim, walk_under_water, climb, crouch, fly, elytra, boat, horse, minecart` | einzelne Fortbewegung | m / km |
| `jumps, fish_caught, animals_bred, villager_trades, items_enchanted, raids_won` | Zähler | Stück |
| `damage_dealt`, `damage_taken` | Schaden (Zehntel-HP) | Herzen |
| `custom_stat` | eigene Statistik, Rohwert | Rohwert |

**`external_progress` wird nicht angeboten**: Die Metrik hat im Produkt keinen Aufrufer (nur
`record_progress_event`). Sie bleibt in `METRICS` (`offered: False`) und gültig, damit bestehende Daten nicht
brechen; sie steht nicht in `api.metrics()`, nicht im Schema-Enum und nicht im Katalog. Ein neues Ziel damit
liefert in der Vorschau eine Warnung („wird nicht automatisch gezählt“).
Nie gezählt und daher nicht angeboten: Erfahrung, Welt-/Biom-Besuch, Advancements.

Einschränkungen: `blocks_placed` zählt jede Benutzung des Items; `items_picked_up` ist durch Fallenlassen und
Aufheben treibbar; Dimensionen (Nether/End) lassen sich in den Statistiken nicht trennen.

## Belohnungen und Sicherheitsmodell

Typen (`challenge_rewards.REWARD_TYPES`): `item`, `xp_levels`, `temp_perk`, `title`, `particle_trail`,
`announcement`.

- **item**: nur aus der Whitelist `ITEMS` (Diamant, Smaragd, Gold-/Eisenbarren, Netheritplatten, Lapis, Redstone,
  Kohle, Goldener Apfel, Goldene Karotte, Steak, Brot, Kuchen, Keks, Erfahrungsfläschchen, Enderperle,
  Feuerwerksrakete, Namensschild, Sattel, Leine, Buch, Bücherregal, Fackel, Eichenstamm, Pfeil, Shulkerschale,
  Totem, Diamantspitzhacke, Diamantschwert), Menge 1–64.
- **xp_levels**: 1–100. **temp_perk**: `fly` (LuckPerms-Gruppe `challenge_fly`, `essentials.fly`) oder
  `winner_group`, 1–30 Tage; zweiter Gewinn verlängert. **title**: 1–32 Zeichen aus festem Zeichensatz.
  **particle_trail**: Partikel aus `PARTICLES` (11), 1–30 Tage, Emission alle 10 s. **announcement**: bis
  200 Zeichen, Platzhalter `{challenge}`, `{winner}`.
- Der Katalog bleibt bewusst darunter: höchstens 3 Diamanten je Paket, Totem nur 1× (Dorfretter), XP ≤ 25
  Level, Fliegen höchstens 7 Tage, Spuren höchstens 7 Tage, keine Netheritplatten/Shulkerschalen/Werkzeuge
  (Test `test_rewards_are_whitelisted_moderate_and_rotate`).

Sicherheit: jeder Befehl entsteht aus einer festen Vorlage; Spielerziel nur `^[A-Za-z0-9_]{1,16}$` oder
kanonische UUID; Items/Partikel/Perks nur aus Whitelists; Texte nur JSON-kodiert (tellraw/Scoreboard), ohne
Zeilenumbrüche, Steuerzeichen und `§`; der Ausführer verweigert Befehle mit Zeilenumbruch. Alte
`command_template`/`economy`/`recipe` werden nie ausgeführt (landen im `legacy`-Block).

### Journal und Ausfallsicherheit (Nachbesserung C1/C2)

- **Doppelvergabe ausgeschlossen**: Grant-ID `cid|pid|paket|index`; vor der Ausführung `in_progress`. Findet ein
  Neustart `in_progress`, wird nicht wiederholt, sondern `needs_review`.
- **RCON-Ausfall (C1)**: Der Takt führt Vergaben, Perk-Ablauf, Spuren und Login-Meldungen nur aus, wenn `list`
  antwortet (`summary["rcon_available"]`). Transportfehler (`RconUnavailable`: Verbindung verweigert, `rcon-cli`
  fehlt, Login abgelehnt) zählen **nicht** als Versuch; der Lauf stoppt, die Vergabe bleibt `pending`. Der Ausfall
  wird einmal geloggt (`meta.rcon_down_since`), nicht alle 10 s; Rückkehr einmal. Eine Zeitüberschreitung nach dem
  Senden (`RconAmbiguous`) parkt Item/XP als `needs_review` (Wiederholen könnte doppelt vergeben). Gewöhnliche
  Befehlsfehler zählen weiter (max. 10 Versuche, dann `failed`).
- **Erneut einreihen**: `api.retry_grant(paths, grant_id, confirm_review=False)`; `needs_review` nur mit
  `confirm_review=True` (Admin hat geprüft). `api.list_grants(paths, status=None)` für die Admin-Ansicht.
- **Titel (C2)**: Die Befehle laufen einzeln. `scoreboard …` sind erforderlich (sichtbarer Titel), `lp/tab/team …`
  best effort. Fehlen nur LuckPerms/TAB, ist die Vergabe `done` mit `partial_errors` und „Teilerfolg“ in
  `last_error`/Log. Scheitert ein erforderlicher Befehl, ist es ein normaler Fehlversuch.
- **Offline-Gewinner**: item, xp_levels, title warten auf den Login; perk und announcement laufen sofort.

### Paket-Reservierung bei Rotation (C4)

`selection: round_robin` wählt reihum. Das Paket wird **beim Start reserviert** (`selections[cid]`, der Zähler des
`rotation_key` steigt einmal). Gewählt wegen Robustheit: Login-Meldung, Anzeige und spätere Vergabe nennen
garantiert dasselbe Paket, auch bei parallelen Challenges mit gleichem Schlüssel (eine Schätzung aus dem
Live-Zähler wäre falsch). Ohne Gewinner (abgebrochen, gelöscht, deaktiviert, ohne Sieger beendet) und ohne
Vergabe wird die Reservierung zurückgegeben; der Zähler wird nur zurückgesetzt, wenn ihn niemand inzwischen
weitergedreht hat. Vor dem Start zeigt der Text ehrlich „reihum: A / B / C“. Challenges, die schon vor der
Einführung liefen, bekommen die Reservierung im nächsten Takt. Kürzt man den Pool während des Laufs, fällt ein
ungültiger Index auf Paket 1 zurück (kein „kein Paket“).

## Zeitsteuerung

Intern **UTC** (`…Z`). Eingaben `start_local`/`end_local` sind Wanduhrzeit in der Zeitzone aus `TZ` (Add-on-Option
`timezone`, Standard Europe/Berlin; `zoneinfo`, sonst eingebauter EU-Fallback). Nicht existierende Zeit
(Frühjahr 02:30) → Offset vor der Umstellung; doppelte Zeit (Herbst) → die erste. Start: `manual`, `immediate`
(nächster Takt) oder `scheduled`. Ende: `manual`, `scheduled`, `duration` (ab dem echten Start; `end_at` wird beim
Start gesetzt) oder `first_completion` (läuft ohne Zeitlimit bis jemand fertig ist). Pause zählt nicht; End-/
Dauerzeiten laufen in der Pause weiter. Die alte UI bezeichnet ihre Zeitfelder ausdrücklich als UTC; sie werden
jetzt vom Scheduler ausgewertet (D2, getestet über den Handler).

## Katalog und Pakete

`challenges_catalog.json` (catalog_version 2), geprüft gegen `challenges_catalog.schema.json` durch den Lader
(`api.load_catalog`); defekte Einträge werden übersprungen und gemeldet, nie fatal. Alle Vorlagen enden nach
Dauer (`end_mode: duration`): ein `first_completion`-Gewinner steht am Ende der Laufzeit fest. Jede Vorlage hat
3 Belohnungspakete (reihum, `rotation_key` = Vorlagen-ID) und eine Ankündigung. Kategorien: sammeln, laufen,
kampf, bauen, entdecken, ueberleben, zeit.

| id | Name | Kategorie | Schwierigkeit | Dauer | Gewinner | Ziel |
|---|---|---|---|---|---|---|
| weitwanderer | Weitwanderer | laufen | mittel | 7 T | Erster | Zu Fuß 5.000 m |
| erzbaron | Erzbaron | sammeln | leicht | 2 T | Erster | 64 Eisenerz |
| nachtwache | Nachtwache | kampf | schwer | 5 T | Höchster Wert | Zombies, Richtwert 30 |
| holzfaeller | Holzfäller | sammeln | mittel | 7 T | Erster | 64 Eichen-, 64 Fichten-, 64 Birkenstämme |
| erntemeister | Erntemeister | sammeln | leicht | 7 T | Höchster Wert | Weizen, Richtwert 200 |
| angler | Petri Heil | sammeln | leicht | 2 T 12 Std | Erster | 25 Fänge |
| diamantenfieber | Diamantenfieber | sammeln | schwer | 7 T | Erster | 10 Tiefenschiefer-Diamanterze |
| sprintkoenig | Sprintkönig | laufen | leicht | 1 T | Alle | Sprinten 2.500 m |
| marathon | Marathon | laufen | schwer | 7 T | Erster | Zu Fuß 42,2 km |
| monsterjaeger | Monsterjäger | kampf | mittel | 7 T | Höchster Wert | Mobs, Richtwert 150 |
| skelettjaeger | Skelettjäger | kampf | leicht | 2 T | Erster | 25 Skelette |
| dorfretter | Dorfretter | kampf | schwer | 7 T | Erster | 1 Raid gewonnen |
| fackeltraeger | Fackelträger | bauen | leicht | 2 T 12 Std | Erster | 150 Fackeln setzen |
| steinmetz | Steinmetz | bauen | mittel | 7 T | Höchster Wert | Steinziegel, Richtwert 300 |
| aufforster | Aufforster | bauen | leicht | 7 T | Alle | 40 Eichen-Setzlinge |
| seefahrer | Seefahrer | entdecken | mittel | 7 T | Erster | Boot 3.000 m |
| tiefseetaucher | Tiefseetaucher | entdecken | mittel | 7 T | Erster | Schwimmen 1.500 m + Unter Wasser 500 m |
| reiter | Reiter | entdecken | leicht | 2 T 12 Std | Erster | Pferd 4.000 m |
| tierzuechter | Tierzüchter | ueberleben | leicht | 7 T | Erster | 20 Tiere züchten |
| handelsprofi | Handelsprofi | ueberleben | mittel | 7 T | Höchster Wert | Handel, Richtwert 25 |
| kochkuenstler | Kochkünstler | ueberleben | leicht | 4 T | Erster | 3 Kuchen |
| tagesspieler | Tagesspieler | zeit | leicht | 1 T | Alle | 2 h Spielzeit |
| wochenend_dauerspieler | Wochenend-Dauerspieler | zeit | mittel | 2 T 12 Std | Alle | 6 h Spielzeit |
| ferien_dauerbrenner | Ferien-Dauerbrenner | zeit | schwer | 7 T | Höchster Wert | Spielzeit, Richtwert 30 h |

Bei „Höchster Wert“ ist das Ziel nur der Richtwert für den Fortschrittsbalken; es gewinnt, wer am meisten hat
(mindestens > 0).

Pakete (`api.start_package`, alles oder nichts, alle Challenges parallel):

| id | Inhalt | Dauer |
|---|---|---|
| `probewoche` | Weitwanderer, Erzbaron (128 Erze), Nachtwache | 7 T |
| `wochenende` | Petri Heil, Fackelträger, Wochenend-Dauerspieler | 2 T 12 Std |
| `ferienwoche` | Weitwanderer (8 km), Monsterjäger (250), Aufforster (80), Tierzüchter (30), Ferien-Dauerbrenner (40 h) | 7 T |
| `dauerrotation` | Tagesspieler, Sprintkönig, Petri Heil (12 Fänge) | 1 T |

„Dauerrotation“: Die API kennt keinen automatischen Neustart. Das Paket wird täglich neu gestartet; der
persistente Zähler sorgt dafür, dass die Belohnung jeder Vorlage reihum wechselt (Test
`test_dauerrotation_rotates_rewards_with_every_start`). Automatisches Wiederholen ist ein offener Punkt.

Tests: `tests/test_challenge_catalog.py` lädt jede Vorlage und jedes Paket, validiert, spielt jede Vorlage per
`preview` → `create_from_template` → `start` → Zählung → Ende → Gewinner → Belohnung durch.

## API-Funktionen (`challenge_api.py`)

Eingabefehler: `ChallengeValidationError(errors, field_errors)` (deutsche Texte, Feldschlüssel wie
`objectives.0.target_value`).

`load_catalog`, `list_templates`, `list_packages`, `metrics` (ohne interne), `reward_catalog` (Whitelists und
Grenzen für Auswahlfelder), `preview` (speichert nichts; Klartext, Fehler je Feld, Login-Vorschau), `create`,
`create_from_template`, `update`, `duplicate`, `start`, `pause`, `resume`, `end` (mit Gewinnern),
`cancel` (ohne Gewinner/Belohnung), `delete` (nur Entwurf/geplant/beendet), `start_package`, `export_json`,
`import_json` (Entwürfe, IDs kollisionsfrei, max. 1 MB **in Bytes** / 100 Einträge), `list_status`,
`list_grants`, `retry_grant`.

**Anlage (C3):** `create`/`create_from_template`/`start_package`/`preview` übernehmen keinen Zustand aus der
Eingabe. Erlaubt ist nur `status` `draft` oder `planned` (alles andere ist ein Fehler, nicht stilles Ändern);
Gewinner, Start-/Endzeitpunkte, Fortschritt, `reward_bundle_index` u. Ä. werden verworfen. Gestartet wird nur über
`start` oder den Scheduler. Das niedrige `machine.save_challenge` bleibt für Wiederherstellung/Altpfad
unverändert (der alte Test legt damit einen abgeschlossenen Eintrag an).

## Handler der alten UI (D1) – ohne sichtbare Änderung

`plugin_browser.challenge_action`: Der Block `if winner:` stand eingerückt auf Aktionsebene; dadurch war
`winner` für `duplicate`/`delete` ungebunden (UnboundLocalError) und `complete` ohne Gewinner endete in
„Unbekannte Challenge-Aktion“. Jetzt steht er unter `complete`. `complete` und `duplicate` laufen über
`challenge_api.end/duplicate` (derselbe Abschlusspfad wie der Scheduler), `delete` bleibt bei
`challenge_machine.delete_challenge(allow_active=True)`, weil die alte UI laufende Challenges bewusst löscht
und `api.delete` das ablehnt (sonst sichtbare Verhaltensänderung). Zusätzlich kann das Formular keine laufende
Challenge mehr anlegen (`status` nur `draft`/`planned`; bestehende Challenges behalten ihren Status). Kein neues
HTML, keine neuen Felder oder Texte. Tests: `tests/test_challenge_handler.py` (Duplizieren, Löschen,
Abschließen mit/ohne Gewinner, Zeitfelder D2, gefälschter Status).

## Migration

Beim ersten Laden werden v1-Dateien migriert (Sicherung `<datei>.pre-v2-<UTC>.bak`, defekte Dateien bleiben
unberührt als `.corrupt-…bak`). Da es früher keinen Scheduler gab, werden `immediate` und vergangene
`scheduled`-Starts geplanter Challenges sowie vergangene Endzeiten aktiver Challenges auf `manual` gesetzt
(Original in `legacy`). Entfernte Felder (participant_mode, tie_break, …) wandern nach `legacy`. Alte Challenges
ohne Belohnungspool erhalten das frühere Verhalten als festes Paket (Titel, Fliegen 7 Tage, Gewinner-Gruppe,
Ankündigung).

## Offene Punkte

- Linux/Live ungetestet: `rcon-cli`-Fehlertexte (Klassifizierung Transport/unklar basiert auf den typischen
  Meldungen), `lp … addtemp … replace`, `parent removetemp`, `execute … particle`, `list`-Format bei Floodgate.
- UI-Anbindung an `challenge_api` nach Mockup `challenges-neu` (inkl. Admin-Ansicht für `failed`/`needs_review`
  mit `list_grants`/`retry_grant`). Dabei die UI-eigenen Abschluss-Effekte (`rotate_exclusive_winner` + `say`)
  entfernen, sonst Ankündigung/Gruppe doppelt (harmlos), und den Hinweis „nur eine aktive Challenge“.
- Automatischer Neustart für „Dauerrotation“ (z. B. Zeitplan-Feld am Paket).
- Echte durchgehende Partikelspur (Emission alle 10 s ist eine Aura), Fortschritt aus Advancements.
- `Dockerfile`: `challenge_api.py` und `challenge_rewards.py` stehen nicht in der CRLF-/chmod-Liste (reine
  Importmodule, Python verträgt CRLF; bei Bedarf ergänzen).
- Balance der Belohnungen und Zielwerte ist eine Schätzung für einen kleinen Familien-/Freundesserver; nach den
  ersten Läufen anpassen.

# Plugin-Pins – Geyser, Floodgate, PacketEvents

## Zweck
Auf Purpur 26.3 (LATEST) blieb Geyser auf 2.11.0 liegen (26.3 braucht ≥ 2.12.0) und Grim startete nicht.
Die drei Plugins sind jetzt fest gepinnt, hashgeprüft und werden ohne „latest“-Abruf installiert.

## Pin-Tabelle
Ort: Datendatei `minecraft-java/rootfs/usr/local/lib/ha-minecraft/plugin_pins.json` (je Plugin: version, build, url, filename, hash_algorithm, hash).
`plugin_pins.py` liest sie beim Import in `PINS` und ergänzt feste Angaben (name, old_patterns, condition) aus `META`.
Alle Einträge werden streng validiert (siehe „Sicherheit“); ein ungültiger eingebauter Eintrag bricht den Import laut ab.

| id | Version / Build | Quelle | Datei | Hash | Bedingung |
|---|---|---|---|---|---|
| geyser-spigot | 2.12.1 / 1313 | https://download.geysermc.org/v2/projects/geyser/versions/2.12.1/builds/1313/downloads/spigot | Geyser-Spigot.jar | sha256 43144c55…9cce | Bedrock aktiv |
| floodgate | 2.2.5 / 141 | https://download.geysermc.org/v2/projects/floodgate/versions/2.2.5/builds/141/downloads/spigot | floodgate-spigot.jar | sha256 21570aff…fd7e | Bedrock aktiv |
| packetevents | 2.14.0 (Modrinth m78nFxYg) | https://cdn.modrinth.com/data/HYKaKraK/versions/m78nFxYg/packetevents-spigot-2.14.0.jar | packetevents-spigot-2.14.0.jar | sha512 18a942cb…63fe3 | Security + Grim aktiv |

Die vollen Hashes stehen in `plugin_pins.json`. „Bedrock aktiv“ = Option `bedrock_enabled` (dieselbe Bedingung wie `prepare_bedrock_support`). Die Presets `BEDROCK_GEYSER`/`FAMILY_STARTER` installieren Geyser/Floodgate nicht mehr allein; bei ausgeschaltetem `bedrock_enabled` gibt es nur eine Logzeile. Sonst würde `bedrock.py disable` die Dateien bei jedem Start wieder nach `plugins-disabled/` verschieben (Lade-/Verschiebe-Schleife).
„Grim aktiv“ = laut `security.effective_anticheat_config` (Profil `off` schaltet Grim ab) `security_enabled` und `grim_enabled` auf PAPER/PURPUR. `plugin_pins.py ensure --options-file` berechnet das; ist die Optionsdatei nicht lesbar/leer oder das Profil ungültig, gilt der Rückfall aus den Optionen (`--grim`, `security_enabled` und `grim_enabled`), mit Logzeile.

## Verhalten
- Aufruf: `ha-minecraft` → `prepare_plugin_pins` (vor `prepare_bedrock_support`) → `plugin_pins.py ensure`.
- Passende Datei mit korrektem Hash vorhanden → kein Download. Veraltete Treffer (Erkennungsmuster) werden entfernt.
- Sonst: laden, Hash prüfen, in temporäre Datei im plugins-Ordner schreiben, atomar (`os.replace`) auf den Zieldateinamen setzen; erst danach werden alte Dateien (z. B. `Geyser-Spigot-2.11.0.jar`) gelöscht.
- Hashabweichung: nicht installiert, Log mit Plugin, Version, erwartet/erhalten; alte Datei bleibt; Start läuft weiter.
- Offline/HTTP-Fehler: Log, Start läuft weiter (mit vorhandener oder ohne Datei).
- Grim aus → PacketEvents wird nicht installiert (vorhandene Dateien werden nicht angefasst). Bedrock aus → Geyser/Floodgate werden nicht installiert; das Deaktivieren übernimmt weiter `bedrock.py disable`.
- Die Grim-2.3.74-Pinlogik (security.py) ist unverändert.
- `bedrock.py prepare` löst nicht mehr über Modrinth „LATEST“ auf; fehlt nach dem Pin-Schritt eine JAR, wird nur geloggt (Status „pending“).

## Bump-Anleitung
1. Nur den Eintrag in `plugin_pins.json` ändern (Version, Build, URL, Dateiname, Hash). Hash aus der Quell-API lesen, nicht aus der geladenen Datei berechnen: GeyserMC aus dem Build-JSON (`.../builds/<build>`, Feld `downloads.spigot.sha256`); Modrinth aus `files[].hashes.sha512`. Die URL muss exakt dem Muster der Quelle entsprechen (sonst lehnt die Validierung ab).
2. Bei geändertem Dateinamen sicherstellen, dass `META[...]["old_patterns"]` die alten Namen erfasst.
3. `python tests/test_plugin_pins.py` und `python tests/test_plugin_pins_ui.py` ausführen. Vor Versionswechseln die Welt sichern.
Ein Override des Owners (siehe unten) hat weiter Vorrang vor dem eingebauten Pin, auch nach einem Add-on-Update; „Zurück auf Add-on-Stand“ löscht ihn.

## Versionen in der Oberfläche (Plugin-Pins-UI)
Mockup: `docs/artefakte/plugin-pins-ui/plugin-pins-ui.html` (vom Owner freigegeben); gebaut ist genau das Gezeigte.

### Dateien im Datenverzeichnis
„/data“ meint hier das persistente Datenverzeichnis des Add-ons (`MINECRAFT_DATA_DIR`, dasselbe wie `--data-dir` von `ensure` und wie `addon-options.yaml`); es überlebt Add-on-Updates. Alle Dateien werden atomar geschrieben (Temp-Datei, `fsync`, `os.replace`).

| Datei | Inhalt |
|---|---|
| `plugin_pins_override.json` | Wahl des Owners je Plugin (gleiche Felder wie `plugin_pins.json`); hat Vorrang vor dem eingebauten Pin |
| `plugin_pins_settings.json` | `check_interval` (off/daily/weekly, Standard daily), `auto_update` (off/patch, Standard off), `backup_before_update` (Standard true); bewusst keine Supervisor-Optionen, `config.yaml` bleibt unberührt |
| `plugin_pins_check.json` | Prüf-Cache: Zeitstempel, je Plugin `latest` (voller Eintrag inkl. Hash), `versions` (neueste zuerst, max. 30), `entries`, `ok`/`error` |
| `plugin_pins_state.json` | von `ensure` geschrieben: tatsächliche Version/Datei in `plugins/`, Quelle (builtin/override), letzter Fehler und Dateimetadaten zum Erkennen eines späteren Austauschs |
| `plugin-pin-backups/` | Kopien alter JARs vor einem Austausch (letzte 6 je Plugin) |

### Ablauf
1. **Prüfen** (nur lesend): GeyserMC `download.geysermc.org/v2/projects/{geyser|floodgate}/versions` und `.../versions/<v>/builds` (Hash = `downloads.spigot.sha256` des höchsten Builds), Modrinth `api.modrinth.com/v2/project/HYKaKraK/version` (sha512 der Datei `packetevents-spigot-*.jar`, nur Releases mit Paper/Spigot/Bukkit-Loader). Timeout 10 s je Aufruf; fällt eine Quelle aus, werden ihre weiteren Aufrufe übersprungen. Höchstens **eine** Logzeile pro Prüfung, keine Sensor-/HA-State-/MQTT-Schreibvorgänge.
2. **Wann**: laut Einstellung (aus/täglich/wöchentlich) beim Serverstart (`plugin_pins.py ensure` ruft zuerst `preflight`), beim Aufruf von Dashboard oder Reiter Plugins im Hintergrund-Thread, wenn der Cache älter als das Intervall ist (auch nach Fehlern gilt das gewählte Intervall), sowie per Knopf „Jetzt prüfen“ (auch bei „aus“).
3. **Wählen**: „Version wählen ▾“ (Liste aus dem Cache; der Hash kommt beim Wählen aus der Quell-API), „Aktualisieren“ (neueste gefundene Version), „Zurück auf Add-on-Stand“ (löscht den Override-Eintrag; ein Override, der dem eingebauten Pin gleicht, wird ebenfalls gelöscht). Die Installation geschieht erst beim nächsten Serverstart über `ensure` (kein Hot-Swap); der Neustart-Knopf neben dem Hinweis ist der vorhandene Weg (`./command?action=restart`) und erscheint nur, wenn er auch sonst möglich ist.
4. **Auto-Update** („nur Patch-Versionen“): in `preflight` nach der Prüfung, nur gleiche Major.Minor mit höherer Patch-Nummer, nur für aktive Plugins (Bedrock bzw. Grim). Aus der gecachten Versionsliste wird der höchste passende Patch gewählt, auch wenn eine neuere Minor-/Major-Version existiert. Fehlt dessen GeyserMC-Hash im Cache, wird er aus der Quell-API geholt. Kein Update ohne gültigen Hash; eine höhere vierte Versionskomponente allein zählt nicht als Patch. Setzt den Override.
5. **Installieren** unverändert: Hash gegen den Pin (Override oder eingebaut), Temp-Datei, atomares Ersetzen, alte JARs erst danach entfernen. Hashabweichung oder fehlender/ungültiger Hash ⇒ nichts installiert, Status rot („Prüfwert stimmt nicht, nichts installiert“), Server startet mit der vorhandenen Datei.
6. **Backup vor Update**: Kopie der alten JAR(s) nach `plugin-pin-backups/`, nur wenn ersetzt wird und die Einstellung an ist. Das Welt-Backup (`create_backup` in `backup.sh`) wird hier bewusst nicht benutzt: es ist eine Shell-Funktion für Welt-Tarballs mit Serverzustand; `ensure` läuft in Python vor dem Serverstart. Schlägt die Kopie fehl, bleibt die bisherige JAR unverändert; die Oberfläche zeigt „Backup fehlgeschlagen, nichts installiert“.

### Oberfläche
- Reiter **Plugins**: Block „Plugin-Versionen (fest gepinnt)“ mit Tabelle Plugin | Eingebaut (Add-on) | Installiert | Neueste gefunden | Status | Aktion für Geyser, Floodgate, PacketEvents; darunter „Letzte Prüfung“ und „Jetzt prüfen“; Block „Einstellungen“ mit Hinweis „Änderung wird erst beim nächsten Serverstart wirksam“. Eine abweichende Wahl erscheint in der normalen Zeile (Installiert z. B. „2.12.0 (von dir gewählt)“, Status „weicht vom Add-on ab“).
- Status: aktuell (grün) · Update verfügbar (gelb) · weicht vom Add-on ab (grau) · Fehler rot mit Klartext („Prüfwert stimmt nicht, nichts installiert“, „Download fehlgeschlagen, vorhandene Datei bleibt“, „Quelle nicht erreichbar“, „Antwort der Quelle unbrauchbar …“) · „noch nicht geprüft“ (grau, vor der ersten Prüfung).
- **Dashboard**: Hinweisband „N Plugin-Updates verfügbar (Geyser 2.12.2, …) → Zu Plugin-Versionen“, nur bei Updates für aktive Plugins. Dabei gelten dieselbe effektive Anticheat-Policy wie beim Start (Profil `off` schaltet Grim ab), `bedrock_enabled` und PAPER/PURPUR als Servertyp.
- Schreibende Wege: `POST ./plugin_pins_action?action=check|select|update|reset|settings`, nur im Adminmodus (wie die übrigen Schreibaktionen); sonst Hinweis und keine Änderung. Bedienelemente sind für Nicht-Admins deaktiviert.
- Einstellungen speichern sich beim Ändern (`onchange`), ohne JavaScript über einen „Speichern“-Knopf (`noscript`).

### Sicherheit
- Plugin-Namen nur aus fester Liste (`geyser-spigot`, `floodgate`, `packetevents`); `geyser-spigot` bleibt die vorhandene interne ID für Geyser.
- Versionen strikt `^\d+(\.\d+){1,3}$`, Build nur Ziffern (Modrinth: `modrinth:` + 6–16 alphanumerische Zeichen), Dateiname nur `[A-Za-z0-9._-]` mit `.jar` und exakt der erwartete Name (Geyser/Floodgate) bzw. `packetevents-spigot-<version>.jar`.
- Download-URL nur `https`, Host `download.geysermc.org`, `api.modrinth.com` oder `cdn.modrinth.com`, ohne Port/Query/Fragment, und exakt gleich dem aus Version und Build gebildeten Muster. Auch jede HTTP-Weiterleitung wird auf HTTPS und diese Hosts geprüft. API-Aufrufe haben 10 s, JAR-Downloads 30 s Timeout und begrenzte Antwortgrößen.
- Hash-Algorithmus fest je Quelle (sha256 GeyserMC, sha512 Modrinth), Hash Pflicht und hexadezimal in der richtigen Länge.
- Override-Einträge werden bei jedem Laden erneut validiert; ungültige werden ignoriert (eingebauter Pin, eine Logzeile bei `ensure`).
- Versionswahl nur aus der geprüften Liste des Caches.
- Modul-Laden, Override-Änderungen und geplante Prüfungen sind innerhalb des UI-Prozesses gegen konkurrierende Threads geschützt.
- „Installiert“ nutzt die Statusdatei nur, solange Größe und Änderungszeiten zur JAR passen; sonst wird `plugin.yml`/`paper-plugin.yml` (begrenzt auf 512 KiB) oder der Dateiname gelesen. Eine gewählte Version wird vor dem Neustart nicht als bereits installiert ausgegeben. Ein eigener Build derselben Version bleibt zurücksetzbar.

## Befund: „Concrete Minecraft version required“
- `plugin_service.resolve_modrinth` wirft diesen Fehler bei `LATEST`. Das betrifft Slugs, die über Modrinth aufgelöst werden: LuckPerms, TAB (`managed_plugin_slugs`) und – vor dieser Änderung – die Preset-Einträge `geyser`/`floodgate`.
- Zusätzlich rief `bedrock.prepare` für fehlende Jars `resolve_modrinth(slug, "LATEST")` auf → Fehler, Bedrock-Status „error“, Start ohne Geyser. Vorhandene (alte) Geyser-Dateien wurden nie ersetzt, weil nur bei fehlender Datei geladen wurde.
- Jetzt: Geyser/Floodgate/PacketEvents laufen nicht mehr über Modrinth-Auflösung und sind von der Minecraft-Version unabhängig; bei LATEST (z. B. 26.3) werden die Pins installiert. Das LuckPerms/TAB-Überspringen bei LATEST bleibt bewusst unverändert.
- Die Presets `BEDROCK_GEYSER`/`FAMILY_STARTER` geben Geyser/Floodgate nicht mehr als Modrinth-Slug aus; die Pins hängen allein an `bedrock_enabled`.

## Hash-Abgleich (29.11.2026, vom Architect gegen die Quell-APIs geprüft)
- Geyser 2.12.1 Build 1313 (sha256) und Floodgate 2.2.5 Build 141 (sha256) stimmen mit der GeyserMC-Download-API überein.
- PacketEvents 2.14.0 (sha512) stimmt mit der Modrinth-API überein (Version m78nFxYg, Spielversion 26.3 gelistet).

## Ungeprüft
Linux/Live-Start und visuelle Browser-Abnahme nicht getestet; Tests nutzen Fake-Fetcher ohne Netz. Der Build-Parser wurde zusätzlich gegen die [offizielle GeyserMC-API-Dokumentation](https://geysermc.org/wiki/api/downloads.geysermc.org/builds/) geprüft.

## Spiegelkopie
Die Pin-Module, JSON-Daten und `bedrock.py` liegen identisch auch unter `hasec-arbeitsordner/homeassist-folder/rootfs/`. Im dortigen Browser und Startskript sind dieselben Pin-Funktionen, UI-Blöcke und Startaufrufe integriert. Bereits vor diesem Auftrag bestehende Unterschiede zur Hauptfassung in den Log-Flut-Bereichen bleiben bestehen, da deren Änderungen ausdrücklich ausgenommen sind; diese beiden Gesamtdateien sind deshalb nicht bytegleich.

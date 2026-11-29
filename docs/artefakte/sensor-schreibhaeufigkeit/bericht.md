# Sensor-Schreibhäufigkeit des HASSOS-Minecraft-Add-ons (Stand 29.11.2026, nur lesend)

Grundlage: Code in `minecraft-java/` und `home-assistant/` auf master@20e0cfb plus ungecommittete Log-Flut-Änderungen im Hauptordner. Alles nur aus dem Code gelesen; Linux/Live und ein echtes HA wurden **nicht** getestet. Aussagen zum HA-Recorder-Verhalten sind HA-Fachwissen und mit „(HA-Annahme)“ markiert.

## Kurzfazit

- Das Add-on schreibt **selbst keine** Zustände per Core-API (`/api/states`, Events): keine Treffer für `api/states`, `/core/api`, `homeassistant_api`. Der einzige Supervisor-Aufruf ist `POST /addons/self/options` (Optionen spiegeln), kein Recorder-Thema.
- Es gibt **zwei Wege**, auf denen Sensoren in HA entstehen:
  1. **Manuelles Paket** `minecraft_package.yaml` (command_line + template). HA fragt die Skripte selbst alle **30 s** ab. Das betrifft die „manuellen HA-Sensoren“ aus fix-c.
  2. **MQTT Discovery** (`mqtt_discovery.py`), Standard **aus** (`mqtt_enabled: false`), Intervall `mqtt_status_interval` = 30 s.
- **Keine** TPS-/Performance-, Challenge- oder Anticheat-Sensoren gehen an HA. Challenge-Tick (20 s) und Security-Poll schreiben nur Dateien, RCON und das Add-on-Log.
- Hauptursache für Recorder-Zeilen: **`latency_ms`**, auf beiden Wegen. Dazu kommt beim Paket die **wechselnde Reihenfolge von `player_sample`**, sobald zwei oder mehr Spieler online sind. Beim MQTT-Weg kommt ein **Neuaufbau der Verbindung alle 30 s** samt erneutem Senden aller Discovery-Daten dazu, das kann das Mosquitto-Log fluten.

## 1. Sensoren/Entities

### A. Manuelles Paket (`minecraft-java/rootfs/usr/local/share/ha-minecraft/home-assistant/minecraft_package.yaml`, gleiche Kopie unter `home-assistant/`)

| Entity | Quelle | Intervall | Schreibt bei |
|---|---|---|---|
| sensor.minecraft_addon_config (Zustand = active_slot, 10 Attribute) | `minecraft_addon_config_sensor.py` main() | 30 s (HA-Poll) | nur Änderung (HA-Annahme), Werte sind praktisch statisch |
| sensor.minecraft_server_status (Zustand online/offline, **38 Attribute**) | `minecraft_server_sensor.py` main() | 30 s (HA-Poll) | jede Attributänderung erzeugt eine neue Zeile |
| binary_sensor.minecraft_server_online | Template auf server_status | bei Änderung der Quelle | nur bei Wertänderung |
| sensor.minecraft_players_online / _java / _bedrock / _max | Template | ” | nur Wertänderung (Join/Leave) |
| sensor.minecraft_bedrock_status, _server_version, _plugin_count, _world_count, _world_exists | Template | ” | selten |
| sensor.minecraft_backup_count, _backup_total, _latest_backup | Template | ” | pro Backup (Standard alle 6 h, wenn Auto-Backup an ist) |
| **sensor.minecraft_latency** (ms) | Template auf `latency_ms` | ” | **fast jeder Poll** |
| sensor.minecraft_active_world_id / _active_world / _active_server_name / _active_owner | Template auf addon_config | ” | nur bei Weltwechsel |

Kein Template hat eine `state_class`, deshalb entstehen **keine** Langzeitstatistiken.

### B. MQTT Discovery (`minecraft-java/rootfs/usr/local/lib/ha-minecraft/mqtt_discovery.py`, nur wenn `mqtt_enabled`)

- `publish_all()` läuft alle `max(interval,5)` s (Standard 30). Jeder Durchlauf baut eine **neue TCP-Verbindung** auf und sendet **22 Discovery-Konfigurationen** (16 sensor, 2 binary_sensor, 1 select, 3 button) mit retain. Dazu kommen availability, der volle `state`-JSON (mit `worlds_dynamic`) und 4 Rohtopics `players/*`. Danach wird die Verbindung getrennt.
- Die Entities haben **keine Attribute** (kein json_attributes_topic), Werte kommen per value_template aus dem state-JSON. Laut HA-Annahme schreibt der Recorder nur bei Wertänderung.
- Häufig ändern sich: **sensor.minecraft_latency**. Alles andere wie bei A.
- Die Rohtopics `minecraft_java/players/*` werden nur bei eigenen MQTT-Sensoren des Nutzers zu Entities.

### C. Sonstige HA-Berührung
- `common.sh` restore_supervisor_options und `plugin_browser.py` (Admin-Speichern) senden `POST http://supervisor/addons/self/options`. Das passiert bei jedem `prepare_options_file`, also bei Start, Stopp, Neustart, Weltwechsel und Backup-Befehlen, und beim Admin-Speichern. Kein Recorder-Eintrag, aber jedes Mal eine Zeile im Add-on-Log („Mirrored …“) und ein Schreibvorgang im Supervisor.

## 2. Schätzung der Schreibvorgänge

Annahmen: Server läuft rund um die Uhr, 30 s Intervall (2 880 Abfragen pro Tag), 0–4 Spieler, Auto-Backup alle 6 h, kein RCON im HA-Core-Container (dort fehlen die Add-on-Bibliotheken, also `player_model` = None und `players` = []). Lokale Latenz schwankt zwischen 1 und 5 ms, deshalb ändert sie sich bei geschätzt 50–90 % der Abfragen.

| Quelle | pro Stunde | pro Tag |
|---|---|---|
| sensor.minecraft_server_status (wegen latency_ms) | 60–108 | 1 400–2 600 |
| zusätzlich durch player_sample-Wechsel (≥2 Spieler) | bis 120 | bis 2 880 (Obergrenze, dann wechselt fast jede Abfrage) |
| sensor.minecraft_latency | 60–108 | 1 400–2 600 |
| Spielerzahl-Sensoren (4) | ~1–4 | ~20–80 (bei 10 Joins/Leaves pro Tag) |
| Backup-Sensoren (3 + Attribute) | <1 | ~4 × 3 |
| addon_config + Welt-Templates | ~0 | ~0 |
| **Summe Paket** | **~120–230** | **~2 900–5 600** |
| **Summe MQTT** (nur latency + Spieler) | ~60–110 | ~1 450–2 700 |

Bei `purge_keep_days` 10 (HA-Standard) stehen damit etwa 30 000–56 000 Zeilen in `states`. Die Attribute von server_status (rund 1–2 KB JSON) werden in `state_attributes` per Hash dedupliziert (HA-Annahme). Neue Attribut-Zeilen entstehen deshalb vor allem durch neue Kombinationen aus Latenz und Spielerreihenfolge. Ist der Server **offline**, bleibt es ruhig: `error` bleibt konstant, `latency_ms` fehlt.

MQTT, unabhängig vom Recorder: 2 880 Verbindungsauf- und -abbauten pro Tag. Das Mosquitto-Add-on protokolliert Verbindungsaufbau und -abbau standardmäßig (HA-/Mosquitto-Annahme), das wären **~5 800 Logzeilen pro Tag** im Broker-Log. Dazu kommen rund 25 Retain-Schreibvorgänge pro Durchlauf (~72 000 pro Tag) im Broker.

## 3. Attribute mit hoher Änderungsrate (sensor.minecraft_server_status)

| Attribut | Änderungsrate | Ursache |
|---|---|---|
| `latency_ms` | fast jede Abfrage | `minecraft_status()` misst die Antwortzeit, gerundet auf 1 ms |
| `player_sample` | jede Abfrage bei ≥2 Spielern | Der Server mischt das Ping-Sample bei jeder Antwort neu (Minecraft-Verhalten, HA-/MC-Annahme). Ohne player_model wird es ungeordnet übernommen. |
| `latest_backup`, `latest_backup_path`, `latest_backup_mtime`, `backup_count`, `backup_total_mb` | pro Backup | backup_stats() |
| `log_count` | täglich (Log-Rotation) | directory_count(logs) |
| `motd`, `protocol`, `minecraft_version` | selten | Ping |
| `worlds`, `world_count`, `world_exists` | selten | world_manager |
| `players` | in HA immer [] (keine Bibliotheken) | — |

Keine Koordinaten, keine Zeitstempel pro Abfrage, keine wachsenden Listen. `worlds_dynamic` steht nicht in `json_attributes` und landet deshalb nicht in HA. Im MQTT-State-JSON ist es enthalten, wird dort aber nur von den Templates gelesen.

## 4. Dämpfungsvorschläge (priorisiert, keine Umsetzung)

| # | Vorschlag | Wirkung | Aufwand | Risiko |
|---|---|---|---|---|
| 1 | `latency_ms` aus `json_attributes` von server_status streichen. sensor.minecraft_latency auf 10-ms-Stufen runden (`(x/10)|round*10`) oder ganz entfernen; bei MQTT `enabled_by_default: false` und gerundeter Wert. | entfernt ~90 % der Zeilen | gering (YAML + 1 Zeile Python) | gering: Latenz wird ungenauer oder ist standardmäßig aus |
| 2 | `player_sample` sortiert ausgeben (`sorted(...)` in minecraft_status bzw. vor dem Attribut) | keine Zeilen mehr durch Reihenfolge-Wechsel | gering | sehr gering |
| 3 | Überflüssige oder veränderliche Attribute aus dem Paket streichen: `latest_backup_mtime`, `latest_backup_path`, `log_count`, `data_dir`, `config_path`, `host`, `port`, `protocol`, `motd` (die Templates brauchen sie nicht) | kleinere Attribut-Zeilen, weniger Wechsel | gering | Nutzer, die diese Attribute in eigenen Karten nutzen, verlieren sie (Changelog-Hinweis) |
| 4 | `scan_interval` 30 → 60 s im Paket, MQTT-Standard 60 s | halbiert den Rest | trivial | Anzeige reagiert langsamer (Auto-Stopp nutzt den Controller, nicht diese Sensoren) |
| 5 | MQTT: Verbindung dauerhaft halten (schon für die Befehle vorhanden). Discovery nur beim Start und nach der HA-Birth-Message `homeassistant/status` = online senden. State nur bei geänderter Nutzlast (ohne Latenz) senden, dazu ein Lebenszeichen etwa alle 5 min. `worlds_dynamic` aus dem State-JSON nehmen. | beseitigt Broker-Logflut und Retain-Schreiblast | mittel | mittel: Wiederverbinden nach Broker-/HA-Neustart muss sauber laufen, braucht Tests |
| 6 | Doku (README/DOCS): Abschnitt „Recorder schonen“ mit `recorder: exclude: entities: [sensor.minecraft_server_status, sensor.minecraft_latency]` bzw. `entity_globs: sensor.minecraft_*_latency` | Nutzer kann sofort dämpfen | gering | keine Historie für ausgeschlossene Entities |
| 7 | Optionen nur dann an den Supervisor spiegeln, wenn sie sich unterscheiden (vorher `/addons/self/info` lesen oder Hash merken) | weniger Supervisor-Schreibvorgänge und Logzeilen bei Start/Stopp | gering–mittel | gering; die Speichern-Logik aus Admin-atomar muss erhalten bleiben |
| 8 | Keine `state_class` einführen, solange es nicht nötig ist (sonst kommen Statistikzeilen dazu) | Vorsorge | — | — |

Empfehlung: zuerst 1, 2, 3 und 6 (zusammen klein, eine Aufgabe, Dateien: beide `minecraft_package.yaml`, beide `minecraft_server_sensor.py`, `mqtt_discovery.py`, README/DOCS, Tests in `tests/test_fix_c.py`). Danach 5 als eigene Aufgabe. 4 und 7 sind optional. Keine UI-Änderung nötig; die Ingress-Statusseite liest `latency_ms` separat über `plugin_browser.status_payload` und ist nicht betroffen.

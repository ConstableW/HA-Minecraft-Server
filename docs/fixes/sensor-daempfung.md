# Sensor-Dämpfung (HA-Recorder schonen)

Grundlage: `docs/artefakte/sensor-schreibhaeufigkeit/bericht.md`, Punkte 1, 2, 3, 6. Linux/Live und echtes HA ungetestet.

## Änderungen
1. **Latenz**: `latency_ms` ist kein Attribut von `sensor.minecraft_server_status` mehr. `sensor.minecraft_latency` (gleiche unique_id/entity_id) ist jetzt ein eigener `command_line`-Sensor, der `minecraft_server_sensor.py --latency` aufruft. Der Modus pingt nur den Server und gibt eine Zahl aus (0 bei offline). Gründe: Das Template konnte ohne Attribut nichts mehr lesen. Der Modus braucht keinen Welt-/Backup-Scan und erzeugt nur einen leichten Status-Ping alle 30 s. Die Rundung auf 10-ms-Stufen geschieht in Python (`round_latency`); das MQTT-`value_template` rundet zusätzlich. Sonst kein MQTT-Umbau.
2. **player_sample** wird case-insensitiv sortiert, in `minecraft_status` und nochmals am Ende von `main()` (auch ohne `player_model`).
3. **Gestrichene Attribute** in `server_status`: `latest_backup_mtime`, `latest_backup_path`, `log_count`, `data_dir`, `config_path`, `host`, `port`, `protocol`, `motd`, `latency_ms`. Suche im Repo: Templates nutzen sie nicht; Dashboard, Doku und Tests lesen sie nicht (nur `sensor.minecraft_latency`, bleibt). Das Skript-JSON selbst enthält sie weiter (Ingress-Statusseite/MQTT-State unverändert).
4. **Doku**: Abschnitt „Recorder schonen“ in `minecraft-java/DOCS.md` und `home-assistant/README.md`.

## Wichtig für Nutzer
Bestehende HA-Automationen und Karten, die `latency_ms` oder die gestrichenen Attribute von `sensor.minecraft_server_status` lesen, müssen angepasst werden (Latenz: `sensor.minecraft_latency`). Die Datei `minecraft_server_sensor.py` im HA-`/config` muss mit dem Paket zusammen aktualisiert werden (neuer Modus `--latency`).

## Nicht umgesetzt
Intervall 60 s, MQTT-Dauerverbindung, Optionen-Spiegelung, `state_class`.

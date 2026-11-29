# Admin gruppiert und Speichern abgesichert

Der Admin-Reiter folgt dem freigegebenen [Mockup](../artefakte/hassos-admin-gruppiert/hassos-admin-gruppiert.html): links fünf Bereiche, rechts genau eine Gruppe, darunter „Verwerfen“, „Änderungen anzeigen“ und „Speichern“. Änderungen markieren die betroffenen Gruppen und Felder. Passwörter werden in der Änderungsübersicht nicht ausgegeben. Die vorhandene Adminmodus-/Logout-Steuerung liegt in der Zugangsgruppe; unangemeldete Nutzer erhalten weiterhin die bisherige Anmeldung.

**Zählabweichung im Auftrag:** Die ausdrücklich aufgelisteten Gruppen und das Mockup ergeben beide **16**, nicht 17 Gruppen. Umgesetzt sind exakt diese 16; alle 67 Optionen aus `CONFIG_FORM_FIELDS` bleiben enthalten. Zentrale Zuordnung: `ADMIN_CONFIG_GROUPS` in `plugin_browser.py`.

| Bereich | Gruppe | Optionsschlüssel |
|---|---|---|
| Server | Grunddaten | `server_name`, `server_owner`, `motd` |
| Server | Spiel | `gamemode`, `difficulty`, `max_players`, `allow_create_worlds`, `block_disruptive_actions_when_players_online` |
| Server | Software & Speicher | `server_type`, `minecraft_version`, `memory_initial`, `memory_max` |
| Server | Autostart & Autopause | `server_autostart`, `enable_autopause`, `idle_shutdown_minutes` |
| Netzwerk | Bedrock / Geyser | `bedrock_enabled`, `bedrock_port` |
| Netzwerk | Playit-Tunnel | `playit_enabled`, `playit_secret`, `playit_public_address` |
| Netzwerk | MQTT | `mqtt_enabled`, `mqtt_status_interval` |
| Netzwerk | RCON | `enable_rcon`, `rcon_password`, `rcon_message_stop_announcement`, `rcon_message_stop_save`, `rcon_message_backup_save` |
| Sicherheit | Anti-Xray | `security_enabled`, `anti_xray_enabled`, `anti_xray_engine_mode`, `anti_xray_manage_defaults`, `anti_xray_manage_nether`, `anti_xray_manage_end` |
| Sicherheit | Grim | `grim_enabled`, `grim_auto_update`, `grim_auto_compatible_beta`, `grim_update_channel`, `grim_punishments_managed`, `grim_public_alerts`, `grim_public_alert_threshold`, `grim_public_alert_interval`, `grim_kick_enabled`, `grim_kick_threshold`, `grim_event_log_enabled`, `grim_event_log_max_entries` |
| Sicherheit | X-Ray-Verdacht | `xray_suspicion_enabled`, `xray_suspicion_alert_threshold`, `xray_suspicion_window_minutes`, `xray_suspicion_rcon_alerts`, `xray_suspicion_alert_cooldown_seconds`, `xray_suspicion_rcon_save_before_scan` |
| Sicherheit | Alarm-Ziele (RCON) | `rcon_alert_target`, `rcon_alert_players`, `rcon_alert_min_severity`, `rcon_alert_cooldown_seconds` |
| Daten | Backup-Auslöser | `enable_auto_backup`, `backup_on_start`, `backup_on_shutdown`, `backup_on_world_switch`, `backup_interval_hours`, `backup_min_interval_minutes` |
| Daten | Backup-Aufbewahrung | `backup_retention_days`, `backup_keep_last` |
| Zugang | Admin-Passwort & Nutzer | `ingress_admin_password`, `ingress_admin_users` |
| Zugang | Plugins & Browser | `plugins_enabled`, `plugin_browser_enabled` |

Nicht eindeutig vorgegebene Zuordnungen: Weltanlage und Schutz bei anwesenden Spielern gehören zu „Spiel“, der Idle-Timer zu „Autostart & Autopause“. Der globale Security-Schalter steht in der ersten Sicherheitsgruppe mit einem Hinweis auf seine übergreifende Wirkung. Allgemeine RCON-Systemmeldungen gehören zu „RCON“, Xray-spezifische RCON-Optionen bleiben beim Verdachtsscore. Backup-Intervall und Mindestabstand gehören zu den Auslösern, Alter und Anzahl zur Aufbewahrung.

## Speichern und Bool-Erhalt

Alle Gruppen bleiben in **einem Formular**. CSS blendet nur ihre Darstellung aus; Felder werden weder entfernt noch deaktiviert. Native Radio-Navigation, Verwerfen und gewöhnlicher Formular-POST funktionieren auch ohne JavaScript.

Das versteckte `config_keys` enthält ohne JavaScript alle Formularfelder. JavaScript beschränkt es beim Speichern auf die tatsächlich geänderten Schlüssel. `coerce_config_updates` interpretiert fehlende Checkboxen ausschließlich innerhalb dieser Liste als `False`. Eine ausdrücklich leere Liste bedeutet keine Änderung; unbekannte Schlüssel werden ignoriert. Die bisherige vollständige Formularsemantik ohne `config_keys` bleibt erhalten. Bestehende Teilformulare anderer Reiter behalten ihre expliziten Feldlisten.

Der Server vergleicht gegen die aktuellen Optionen: unveränderte Rohwerte werden vor Normalisierung und Grenzwertkorrektur ausgelassen, danach auch semantisch unveränderte Werte. Leere Passwortfelder bleiben unverändert. Ohne Änderungen wird nicht geschrieben. Der Admin-Reiter aktualisiert sich nicht automatisch während Start-/Stop-Vorgängen, damit Eingaben erhalten bleiben.

Der Browser-Schreibpfad validiert zunächst alle Formularänderungen und bereitet mit den bisherigen YAML-/JSON-Serializern alle verfügbaren Zieldateien in temporären Dateien im jeweiligen Zielverzeichnis vor. Erst danach beginnt `os.replace`. Bei einem Pflichtdatei-Fehler werden bereits ersetzte Dateien aus den gesicherten Originalbytes wiederhergestellt beziehungsweise zuvor nicht vorhandene Ziele entfernt; temporäre Dateien werden aufgeräumt. Runtime-YAML und lokale Supervisor-JSON bleiben optional, ihre Fehler werden ausdrücklich gemeldet. Der Admin erhält getrennte Meldungen für „Speichern“ und „Supervisor“ einschließlich Fehlergrund und bei gespeicherten Änderungen eines Neustart-Hinweises. Die Supervisor-Übernahme erfolgt erst nach erfolgreichem lokalem Speichern; fehlendes Token oder Nichterreichbarkeit machen dieses nicht rückgängig. Eine Schreibsperre verhindert überlappende Transaktionen im Browserprozess. Bei zusätzlichem Rücknahmefehler wird die unvollständige Wiederherstellung ausdrücklich gemeldet; eine atomare Transaktion bei Prozessabsturz über mehrere Dateien ist damit nicht zugesagt.

Die Hauptnavigation ruft nur die Renderer des gewählten Reiters auf. JAR-Verzeichnisse werden nur bei geöffnetem Plugins-/Mods-Reiter gelesen. Die Darstellung anderer Reiter und deren Fachlogik sind unverändert.

## Prüfung

- `python tests/test_admin_grouped.py`: 12 Tests bestanden; automatische Einbindung durch die vorhandene `test_*.py`-Schleife in `tests/run.sh`.
- `python tests/test_security.py PluginBrowserPermissionsTests`: 8 bestehende Tests bestanden.
- Chromium: Gruppenwechsel, genau eine sichtbare Gruppe, Marker, Übersicht ohne Klartextpasswörter, Reset, Tastatur, Speichern und No-op mit JS, Bool-Erhalt ohne JS, mobile Breite ohne horizontalen Überlauf; keine JS-Fehler.
- Screenshots: [dunkel](../artefakte/hassos-admin-gruppiert/umsetzung-dunkel.png), [hell](../artefakte/hassos-admin-gruppiert/umsetzung-hell.png), [mobil](../artefakte/hassos-admin-gruppiert/umsetzung-mobil.png).
- Kein vollständiger Testlauf und kein Test auf einem laufenden Home-Assistant-Addon. HASEC übernimmt den vollständigen Prüflauf. Produktdatei und neuer Python-Test bleiben LF.

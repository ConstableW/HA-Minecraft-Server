# Log-Flut im Addon-Log

## Ursachen (Schätzung pro Minute, vorher)

Jede `rcon-cli`-Abfrage öffnet eine neue RCON-Verbindung; der Server schreibt dafür 3 Zeilen
(`Thread RCON Client … started`, `Rcon issued server command: /list`, `… shutting down`).
Die Serverkonsole (`/start`) läuft ungefiltert nach stdout = Addon-Log.

| Quelle | Stelle | Verbindungen/min |
|---|---|---|
| Challenge-Tick, `list`, alle 10 s | `bin/ha-minecraft` (`CHALLENGE_POLL_INTERVAL_SECONDS`), `challenge_machine.py` Executor | 6 |
| MQTT-Exporter / HA-Sensor / Admin-Seite, `player_model.rcon_list` | `player_model.py`, `mqtt_discovery.py`, `plugin_browser.py` | 2–6 |
| Autopause (Sensor → `rcon_list`), 60 s | `bin/ha-minecraft` `autopause_loop` | 1 |
| `/challange`-Burst (je Antwortzeile ein `rcon_cmd`) | `challenge_bridge_loop` | ~9 in 1 s |
| `[security] Xray-Stats`, alle 30 s | `security.py` `log_runtime_summary_if_changed` | 2 Zeilen/min |
| `save-all` vor Xray-Scan (Cooldown 120 s) → `Saved the game` | `security.py` `maybe_save_stats_before_scan` | ~0,5 |
| `[challenge] N Fortschrittsschritt(e)` | `challenge_machine.py` Tick | bis 6 Zeilen/min |

Vorher grob 10–14 Verbindungen = 30–45 Konsolenzeilen + 2 Xray + bis 6 Challenge-Zeilen ≈ 40–50 Zeilen/min.

## Änderungen

- `rcon_client.py`: langlebiger, thread-sicherer `RconClient`; `command()` und `close()`
  verwenden denselben reentranten Lock. Direkt nach dem Befehl wird ein leeres Wächter-Paket
  (Typ 0, eigene Request-ID) geschickt. Alle Antwortpakete der Befehls-ID werden bis zur
  Wächter-Antwort gesammelt (maximal 1 MiB Nutzdaten, einzelne Pakete maximal 8192 Byte);
  fremde/alte IDs werden übersprungen. UTF-8 wird erst nach dem Zusammenfügen dekodiert.
  Ein automatischer Neuversuch ist nur auf einer wiederverwendeten Verbindung erlaubt,
  wenn der erste Schreibversuch mit BrokenPipe/ConnectionReset bzw. ohne gesendete Bytes
  abbricht. Teilübertragungen, unklare Sendetimeouts sowie Fehler beim Wächter-Senden oder
  Lesen führen zum Schließen und zu `RconError(sent=True)` („Befehl evtl. ausgeführt“),
  **niemals** zum erneuten Senden. Verbindungs-/Auth-Fehler haben `sent=False`.
  CLI `batch` schickt mehrere Befehle über **eine** Verbindung und stoppt beim ersten Fehler:
  Exit **0** erfolgreich (auch ohne Befehle/bei deaktiviertem RCON), **1** mindestens ein
  Befehl möglicherweise gesendet, auch wenn schon der erste beim Lesen scheitert,
  **3** garantiert kein Befehl gesendet (Verbindung/Auth oder sicherer Sendefehler).
  Exit 2 bezeichnet falsche CLI-Argumente und erlaubt ebenfalls keinen Fallback.
  `read_snapshot`/`store_snapshot` (kurzer, prozessübergreifender `list`-Cache, TTL 15 s) und `allow_log`
  (Log-Drossel). Snapshot und Drossel sind nur aktiv, wenn `HA_MINECRAFT_RUNTIME_CACHE_DIR` gesetzt ist
  (setzt `bin/ha-minecraft` auf `/tmp/ha-minecraft-cache`).
- `player_model.rcon_list` und der Challenge-Executor (`list`) nutzen den gemeinsamen Snapshot.
- Challenge-Tick-Intervall 10 s → 20 s (Fortschritt/Belohnungen sind nicht sekundenkritisch; so liest der Tick
  immer frisch, die anderen Abfrager teilen sich seinen Snapshot).
- `challenge_bridge_loop`: alle Zeilen einer Antwort über eine Verbindung; Fallback `rcon_cmd`
  je Zeile ausschließlich bei Exit 3. Bei Exit 1 oder unbekanntem Abbruchcode wird nichts nachgesendet.
- Logzeile `[challenge] N Fortschrittsschritt(e)` höchstens alle 5 Minuten, bei N=0 nie.
- `console_filter.py` (neu) + Option `log_filter_console_noise` (Standard `true`; config.yaml options/schema,
  `options_config.py`, Admin-Seite/RCON-Gruppe in `plugin_browser.py`, README/DOCS). Gefiltert wird nur die Weiterleitung
  nach stdout, zeilenweise ohne Puffer: `Thread RCON Client … started/shutting down`, `Rcon issued server command: /list`
  bzw. `/save-all [flush]`, `[Rcon: Saved the game]`, `]: Saved the game` (jeweils am Zeilenende,
  danach höchstens Leerraum). Vollständige Schutzliste, ohne Beachtung der Groß-/Kleinschreibung:
  die ganzen Wörter `WARN`, `WARNING`, `ERROR`, `FATAL`, `SEVERE`; die Teiltexte `Exception`,
  `Caused by:`, `Traceback`, `Stacktrace`, `stack trace`; eingerückte Stack-Zeilen nach dem Muster
  `^\s+at [\w.$]+\(` (also `at …(` nach führendem Leerraum). Diese Zeilen werden nie gefiltert.
  `logs/latest.log` bleibt vollständig; der Filtercode und sein Standard `true` bleiben unverändert.
- Dockerfile: neue Dateien in `sed`/`chmod`-Liste.
- Übersetzungen: im Projekt gibt es keine `translations/`-Dateien; nichts zu ergänzen.

## Danach (Schätzung)

~4–5 RCON-Verbindungen/min statt 10–14, `/challenge`-Burst 1 statt ~9 Verbindungen, und mit Standardoption
erscheinen davon 0 Zeilen im Addon-Log. Übrig: Xray-Zeile (2/min, siehe unten), echte Ereignisse.

## Xray-Stats-Zeile (security.py) – ERLEDIGT

**Erledigt (29.11.):** `log_runtime_summary_if_changed` vergleicht jetzt `runtime_summary_stable_key` (Text ohne `Scan=…`, auch am Ende/fehlend) und loggt gleiche Inhalte höchstens alle `RUNTIME_SUMMARY_REPEAT_SECONDS = 600` s (`time.time`, im Zustand `last_runtime_summary_at`/`last_runtime_summary_stable` persistiert; Altzustand ohne diese Schlüssel wird toleriert). Geänderter Inhalt wird sofort geloggt; die Zeile enthält weiter den Zeitstempel. Test: `tests/test_security_xray_log.py`. Der folgende Text ist die ursprüngliche Analyse.


`log_runtime_summary_if_changed` vergleicht den kompletten Text, der `Scan=<Zeitstempel>` enthält; der ändert sich bei
jedem Scan, deshalb wird alle 30 s geloggt. Vorschlag (security.py, `log_runtime_summary_if_changed`, in dieser Kopie Z. 2952–2961; Zeilen verschieben sich):

```python
import re
def log_runtime_summary_if_changed(paths, payload, min_interval=600):
    summary = xray_runtime_summary(payload)
    if not summary:
        return
    stable = re.sub(r"Scan=[^,]*, ", "", summary)           # Zeitstempel nicht vergleichen
    state = read_xray_state(paths)
    now = time.time()
    if state.get("last_runtime_summary_stable") == stable and now - float(state.get("last_runtime_summary_at") or 0) < min_interval:
        return
    state["last_runtime_summary"], state["last_runtime_summary_stable"] = summary, stable
    state["last_runtime_summary_at"] = now
    write_xray_state(paths, state)
    log(summary)
```

Ebenso erzeugt `save-all` (`maybe_save_stats_before_scan`, Z. 2535–2543) beim Xray-Scan `Saved the game`; der Filter blendet die Zeile aus, die Abfrage selbst bleibt (Option `xray_suspicion_rcon_save_before_scan`).

## Offen / ungetestet

- Linux/Live ungetestet (Prozesssubstitution `> >(python3 …)`, echter Minecraft-Server). Das RCON-Protokoll ist gegen einen Test-Server geprüft, nicht gegen Paper.
- Die Antwort des Servers in `rcon-cli`-Aufrufen von `security.py`/`plugin_browser.py` nutzt weiter einen Prozess je Befehl (security.py nicht änderbar).
- Host-Prüfung 29.11.2026: `test_rcon_client.py` (12 Tests) und `test_log_flut.py`
  (20 Tests) direkt grün; Gesamtprüfung mit Git-Bash und `HA_TEST_BASH` grün
  (Exit 0, 32 Suiten, 521 unittest-Fälle, ein Skip), einschließlich `test_fix_c.py`.
  Für den Lauf wurde nur der feste `/tmp`-Diagnosepfad des Testharness in die Kopie
  umgeleitet und dessen abschließendes Aufräumen ausgesetzt; `tests/run.sh` danach
  bytegenau wiederhergestellt. Kein Test gegen einen echten Minecraft-Server.

## Start-Ausgaben (Zusatz)

- **Plugin-Auflösung** (`build_plugin_list` in `bin/ha-minecraft`): stderr von `resolve_modrinth_plugin_url` wird abgefangen; statt zwei vollen Python-Tracebacks erscheint je Plugin eine Zeile
  `Could not resolve Modrinth plugin '<slug>' for <version>; skipping (<letzte Fehlerzeile>)`. `plugin_service.py` unverändert.
- **LATEST**: `plugin_service.resolve_modrinth` verweigert `LATEST` absichtlich („Concrete Minecraft version required“), weil die Plugin-Kompatibilität an einer konkreten Version hängt.
  Vor dem Serverstart ist die tatsächlich geladene Version nicht eindeutig bestimmbar (der Launcher löst `LATEST` erst beim Download auf; JAR-Dateinamen in /data enthalten nur Build-Nummern, `version.json` liegt erst nach dem ersten Start vor und kann veraltet sein). Deshalb **keine** Abbildung im Aufrufer.
  Das Überspringen ist also gewollt (kein Download unbestätigter Plugins). Empfehlung: `minecraft_version` auf eine konkrete, von Grim/Geyser unterstützte Version pinnen (nicht 26.3, siehe Live-Log); optional später: nach erstem Start `version.json` lesen und beim nächsten Start nutzen.
- **Start-JSON**: `prepare_security_support` leitet stdout von `security.py prepare` nach `/dev/null` (Status steht in `SECURITY_STATUS_FILE`), danach eine Zeile `[security] Security prepared (status: …)`; Fehler/stderr bleiben sichtbar. `prepare_connection_throttle` gibt nur noch `[security] Connection throttle prepared` aus.
- Der Beleg `docs/artefakte/userinputs/einfuegung-1-9adda0da.txt` lag in dieser Arbeitskopie nicht vor; Umsetzung nach Beschreibung.

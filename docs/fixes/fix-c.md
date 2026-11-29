# fix-c: Spielerstatus, Prozessende und manuelle HA-Sensoren

## 1. Unbekannte Spielerzahl — behoben

**Problem/Ursache:** Der Controller ersetzte fehlende/null-Spielerzahlen durch 0 (`minecraft-java/rootfs/usr/local/bin/ha-minecraft:380`, jq-Auswertung jetzt Zeile 391). Damit konnte der Leerlauf-Timer weiterlaufen und den Server stoppen. Fehler beim Ping fehlten teilweise im JSON; Namenslisten überschrieben die Gesamtzahl auch bei unvollständigen Samples. Betroffen: `minecraft-java/rootfs/usr/local/lib/ha-minecraft/player_model.py:164`, beide `minecraft_server_sensor.py:227`, MQTT `minecraft-java/rootfs/usr/local/lib/ha-minecraft/mqtt_discovery.py:143` und beide `minecraft_package.yaml:74`.

**Änderung:** Controller liefert `unknown` bei fehlenden, ungültigen oder fehlgeschlagenen Abfragen; nur bekannte 0 zählt als Leerlauf. Die bestehende Else-Verzweigung setzt den Timer zurück (`ha-minecraft:433`). Geschützte disruptive Aktionen werden auch bei unbekannter Zahl blockiert. JSON liefert explizit `null`; HA-Templates und MQTT-Discovery melden die betreffenden Sensoren nicht verfügbar, separate MQTT-Zahltopics liefern `unknown`. RCON-Fehler sind `None`, eine erfolgreich abgefragte leere Liste bleibt `[]` (`player_model.py:25`, `:35`). Vollständige RCON-Listen können die Zahl bestimmen; unvollständige Ping-Samples überschreiben sie nicht. Plattformzahlen bleiben bei unvollständiger Zuordnung unbekannt.

**Test:** `tests/test_fix_c.py`: fehlend/null/negativ/String/Bruchzahl/kaputtes JSON/Abfragefehler; bekannte 0; kontinuierlicher und unterbrochener Leerlauf; geschützte Aktionen; JSON-/MQTT-Fehlerstatus; Ping-Validierung; RCON-Fehler versus leere Liste; vollständige und unvollständige Namen; HA-/MQTT-Verfügbarkeit. Die Ausgangsversion scheiterte an den Regressionen. Nach Korrektur bestehen alle 13 Tests. Bestehende `tests/test_bedrock.py`: 7 Tests bestanden.

**Restrisiko:** `plugin_browser.py` ist ausdrücklich ausgeschlossen und besitzt eigene Null-zu-0-Konvertierungen. Der bestehende Aufruf ohne Statuszahl ist durch die unten dokumentierte Kompatibilitätskorrektur abgesichert. Bei ausdrücklich unbekannten Werten ist dort weiterhin keine durchgängige Anzeige zugesichert; gesonderter Folgeauftrag empfohlen. Nicht standardkonforme/lokalisierte RCON-Listen werden vorsichtig als unbekannt behandelt, der Ping bleibt als Zahlenquelle verfügbar. Keine Prüfung an laufendem HA/Minecraft in dieser Windows-Arbeitskopie.

## 2a. Healthcheck nach Prozessabsturz — bestätigt und behoben

**Problem/Ursache:** `minecraft-java/Dockerfile:57` prüft ausschließlich `/tmp/ha-minecraft-controller-ready`. Der Controller erkannte Prozessenden bereits, setzte jedoch `stopped` und ließ die Datei bestehen (`minecraft-java/rootfs/usr/local/bin/ha-minecraft:1146`).

**Änderung:** Unerwartete Prozessenden setzen `error` (`ha-minecraft:1158`). `update_controller_readiness` entfernt bei Fehler oder Controller-Shutdown die Bereitschaftsdatei, sonst stellt es sie her (`:1162`, Hauptschleife `:1203`). Damit reagiert der bestehende Healthcheck ohne Dockerfile-Änderung. Ein absichtlich gestoppter Server bleibt gesund: Autostart aus, manueller Stopp und Auto-Stopp sind vorgesehene Betriebszustände, in denen der Controller weiter Startbefehle annimmt. Auch ein expliziter Stopp nach einem Absturz quittiert den Fehler. Ein erneuter Start stellt die Bereitschaft wieder her. Controller und Minecraft-Prozess bleiben getrennt.

**Test:** Extrahierte echte Controllerfunktionen mit tatsächlich beendetem Kindprozess (Exit 7), lebender PID, Fehlerzustand/Bereitschaftsdatei, bewusstem Stopp, Wiederanlauf und Controller-Shutdown. `bash -n minecraft-java/rootfs/usr/local/bin/ha-minecraft` bestanden.

**Restrisiko:** Die Erkennung erfolgt im nächsten Controllerzyklus; lange synchrone Befehle können sie verzögern. Ein noch lebender, aber hängender Prozess wird damit nicht erkannt. Der Docker-Healthcheck behält seine 30-Sekunden-Intervalle und drei Versuche. Kein echter Container-Healthcheck unter Windows ausgeführt.

## 2b. Weltauflösung manueller Sensoren — bestätigt und behoben

**Problem/Ursache:** Die manuellen Helfer verwendeten `active_world` als Ordner. Die Container-Helfer nutzen hingegen `world_manager.resolve`; der Controller hält `active_world` als ID und `level_name` als abgeglichenen Ordner (`minecraft-java/rootfs/usr/local/lib/ha-minecraft/world_manager.py:224`, `:226`, `:236`).

**Änderung:** Beide ausgelieferten Python-Helfer sind zwischen `home-assistant/` und `minecraft-java/rootfs/usr/local/share/ha-minecraft/home-assistant/` synchron. Mit Bibliotheken wird dieselbe Weltauflösung verwendet. Ohne Bibliotheken liefert `level_name` den Ordner und `active_world` die getrennte ID; bei fehlender ID wird wie beim World Manager ein Slug gebildet. Siehe jeweils `minecraft_server_sensor.py:96`, `:291` und `minecraft_addon_config_sensor.py:102`, `:110`.

**Test:** Vergleich mit `world_manager.resolve` für abweichende ID/Ordner, ältere level_name-Konfiguration und leere Konfiguration; beide Varianten, beide Status-/Konfigurationsausgaben einschließlich IDs. HA-Templates ebenfalls für beide Varianten geprüft.

**Restrisiko:** Ohne Add-on-Bibliotheken wird die vom Controller abgeglichene Konfiguration vorausgesetzt. Der einfache Standalone-YAML-Leser rekonstruiert keine dynamische Weltliste aus einer noch nicht abgeglichenen, manuell editierten Konfiguration. Bestehende manuelle Installationen müssen die geänderten Helfer und das Package übernehmen.

## Dateien und Prüfung

Geändert: Controller; `player_model.py`, `mqtt_discovery.py`; je beide Kopien von `minecraft_server_sensor.py`, `minecraft_addon_config_sensor.py`, `minecraft_package.yaml`; `tests/test_fix_c.py`; dieser Bericht und der ausdrücklich beauftragte Arbeitsstand `docs/arbeitsstand/ord-hassos-fix-c.md`.

Gezielt ausgeführt: `python tests/test_fix_c.py` (13 grün), `python tests/test_bedrock.py` (7 grün), Bash-Syntaxprüfung (grün). Für Windows: `HA_TEST_BASH` auf Git-Bash, jq 1.8.1 ausschließlich unter `.hasec-tmp/` heruntergeladen und in PATH aufgenommen; TEMP/TMP ebenfalls dort, Python-Bytecode deaktiviert. Vollständige Suite bleibt HASEC vorbehalten. `tests/run.sh` wurde gemäß Grenze nicht ergänzt; der neue Test wurde ausdrücklich separat ausgeführt.

Keine Änderung an README, CHANGELOG oder config.yaml erforderlich. Vorschlag für einen späteren Changelog: „Unbekannte Spielerzahlen verhindern falschen Auto-Stopp; Prozessabstürze machen den Healthcheck ungesund; manuelle HA-Sensoren unterscheiden Welt-ID und Ordner.“ Keine ausgeschlossenen Dateien oder Git-Metadaten geändert. Alle Verdachtsfälle bestätigt, keiner als nicht zutreffend eingestuft.


## Nachprüfung: Rückwärtskompatibilität von load_players — behoben

**Problem/Ursache:** Der neue Default `status_count=None` unterschied einen Altaufruf ohne viertes Argument nicht von einer ausdrücklich unbekannten Ping-Zahl. `plugin_browser.py:758` mischt das Ergebnis des Drei-Argument-Aufrufs per `data.update` in den bereits abgefragten Ping-Status. Bei deaktiviertem/fehlgeschlagenem RCON wurde dadurch eine bekannte Gesamtzahl mit `None` überschrieben und als 0 angezeigt.

**Änderung:** `player_model.py:167` verwendet einen privaten Sentinel für das ausgelassene Argument. Ohne vollständige RCON-Liste liefert dieser Altaufruf keinen `players_online`-Schlüssel, sodass die vorhandene Ping-Zahl beim Zusammenführen erhalten bleibt. Die bisherigen Namens-/Plattformdetails bleiben verfügbar. Vollständige RCON-Antworten liefern weiterhin ihre bekannte Gesamtzahl einschließlich 0. Explizites `None` bedeutet unverändert unbekannt; explizite Ping-Zahlen werden unverändert geschützt. `plugin_browser.py` wurde nicht geändert.

**Kompatibilitätsprüfung:** Alle Aufrufer per Repository-Suche geprüft. Beide Sensorhelfer und `mqtt_discovery.state_payload` übergeben die Zahl ausdrücklich. `player_model.rcon_list` und `parse_rcon_list` werden außerhalb der Tests nur innerhalb des Moduls aufgerufen; die gleichnamigen Funktionen im Plugin-Browser sind davon unabhängig. `build_player_model` bleibt unverändert. Die Signaturen von `mqtt_discovery.state_payload` und `discovery_entities` sind unverändert, ihre bestehenden Aufrufer passen weiterhin. Die beabsichtigte Änderung der MQTT-Daten bei unbekannten Zahlen bleibt bestehen und wird durch die vorhandenen JSON-/Discovery-Tests abgedeckt.

**Regression/Ergebnis:** Neuer Test bildet den bisherigen Drei-Argument-Aufruf und `data.update` nach: RCON deaktiviert oder OSError, Ping-Zahl 0/4, leeres/unvollständiges Sample. Vor Korrektur alle sechs Teilfälle rot, danach grün. Zweiter neuer Test sichert vollständige RCON-Listen beim Altaufruf ab. Finale Befehle: `python tests/test_fix_c.py` — 15 Tests bestanden; `python tests/test_bedrock.py` — 7 Tests bestanden. Beim ersten Gesamtlauf dieser Nachprüfung fehlte das inzwischen entfernte temporäre jq (fünf Controller-Teilfälle rot). Nach erneutem Download von jq 1.8.1 ausschließlich nach `.hasec-tmp/jq.exe` bestand die Wiederholung vollständig. Git-Bash/PATH/TEMP/TMP/Bytecode-Einstellungen wie oben.

**Restgrenze:** Ohne übergebene Ping-Zahl und ohne vollständiges RCON kann die Bibliothek selbst keine Gesamtzahl rekonstruieren; sie erhält die bereits beim Aufrufer vorhandene Zahl. Plattformzahlen aus Namenssamples sind im Altaufruf weiterhin keine Garantie einer vollständigen Zuordnung. Für neue Aufrufer ist das explizite vierte Argument vorgesehen.

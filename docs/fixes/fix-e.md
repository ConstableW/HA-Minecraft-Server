# Fix E – Anticheat, Grim und Security

## Ergebnis und Umfang

A1–A7 und A9 sind behoben. A8 ist für die Kickoptionen angebunden; die Alert-Presets bleiben aus den unten genannten Gründen offen. Keine Formulare, Beschriftungen oder Layouts geändert. Controller und Welten-Code unverändert.

Die Änderungen liegen in `minecraft-java/rootfs/usr/local/lib/ha-minecraft/security.py`, `tests/test_security_fix_e.py` und dem Einbindungskommentar in `tests/run.sh`. Die neue Suite wird wie die vorhandenen Python-Suiten über `tests/test_*.py` in einem eigenen Prozess ausgeführt.

## A1 – Gefälschte Grim-Verstöße aus Chat und Befehlen

- **Ursache:** Unverankerte Suche nach einem Grim-Muster innerhalb beliebiger Logzeilen.
- **Änderung:** Vollständiges Zeilenformat prüfen: bekannter INFO-Logheader, unmittelbar anschließend `[GrimAC]` oder das bekannte `Grim`-Alertformat, vollständiger Spielername, Check und VL. Chatpräfixe, protokollierte Spielerbefehle und fremde Plugin-Präfixe passen nicht. Unbekannte Formate werden nicht sanktioniert.
- **Tests:** `test_a1_rejects_chat_commands_and_ambiguous_sources` enthält unter anderem `<Mallory> Grim Alice failed Fly (x20)` und `issued server command`. Kein Ereignis und kein Kick. `test_a1_accepts_only_known_alert_formats` und die bestehende Suite prüfen zulässige Formate.

## A2 – Dauerhafter Lesestand statt Anzeigehistorie

- **Ursache:** Bereits verarbeitete Zeilen wurden nur anhand der begrenzten/löschbaren Ereignisliste erkannt.
- **Änderung:** `security/grim-log-cursor.json` speichert Dateiidentität, Byteoffset und einen Inhaltsanker vor dem Offset. Erste Beobachtung ohne Cursor setzt die Basis ans Dateiende; vorhandene historische Meldungen werden nicht nachträglich sanktioniert. Rotation, Verkleinerung und erkannte Trunkierung mit erneutem Wachstum beginnen bei der neuen Datei. Unvollständige Zeilen bleiben für den nächsten Poll stehen; ein Ereignislimit verwirft keinen Rest. Löschen/Kürzen der Anzeige verändert weder Cursor noch Cooldowns.
- **Tests:** `test_a2_51_entries_trim_clear_and_reload_never_replay`: 51 Meldungen, Kürzen auf 50, erneuter Scan 0, Löschen, erneuter Scan 0, neue Meldung 1. Weitere A2-Tests prüfen historische Erstbeobachtung ohne Sanktion, begrenzte Verarbeitung, identische neue Meldungen, Teilzeilen, Rotation und Copytruncate.
- **Betriebsgrenze:** Manuelles Entfernen/Verlust des Cursors führt sicherheitshalber zu einer neuen Basis am Dateiende. Der vorhandene Bestand wird dann nicht nachgeholt. Byteidentisches Überschreiben am selben Inode ist anhand des Inhaltsankers allein nicht unterscheidbar.

## A3 – Bedrock-Namen vollständig erhalten

- **Ursache:** Die Wortgrenze im Parser schnitt das führende `.` ab und machte aus `.Alice` den Java-Spieler `Alice`.
- **Änderung:** Vollständigen Namen aus dem verankerten Format übernehmen. Punkt bleibt in UUID-Zuordnung, Score, Onlineprüfung und Kickziel erhalten.
- **Test:** `test_a3_bedrock_name_kept_through_uuid_score_and_kick` legt beide Spieler mit verschiedenen UUIDs an und belegt: nur Bedrock-Score und exakt `kick .Alice ...`.
- **Korrektur Etappe 1:** `bedrock_players_checked_by_grim` steht in `security.py` bereits auf `False`. Grim prüft Bedrock-Spieler nicht; diese Backend-Aussage benötigt keine zusätzliche UI-Änderung.

## A4 – Gemeinsame Sperre und eindeutige Schreibdateien

- **Ursache:** Controller und HTTP-Threads verarbeiteten dieselben Zustände gleichzeitig. PID-basierte temporäre Dateinamen kollidierten innerhalb eines Prozesses.
- **Änderung:** Reentrante Thread-Sperre plus Prozesssperre auf `security/security.lock`: Linux `fcntl.flock`, Windows Bytebereichssperre mit `msvcrt`. Vollständige Ereignisverarbeitung, Kombinationen, Kickentscheidung, Cooldowns und Security-Mutationen laufen unter dieser Sperre. Temporäre Dateien sind je Schreibvorgang eindeutig und werden geschlossen, bevor `os.replace` ausgeführt wird. Ersetzung innerhalb eines Prozesses zusätzlich serialisiert, weil Windows auch mit verschiedenen Quelldateien gleichzeitige Ersetzungen desselben Ziels ablehnen kann.
- **Löschpfade:** `atomic_write_text` sperrt Ersetzungen von `grim-events.jsonl` mit derselben Prozesssperre. Damit bleiben vorhandene Browser- und CLI-Aufrufe unverändert nutzbar. `clear_security_events` nutzt dieselbe Infrastruktur.
- **Kicks:** Gemeinsamer Spieler-Cooldown für VL- und Kombinationskicks; Reservierung wird vor RCON persistiert. Ein unklarer RCON-Ausgang führt damit nicht sofort zu einem zweiten Kickversuch. Bei fehlgeschlagenem RCON kann ein weiterer Versuch erst nach dem Cooldown erfolgen.
- **Tests:** `test_a4_parallel_status_threads_exactly_one_kick` (acht Threads), `test_a4_parallel_processes_share_cursor_and_cooldown` (drei Spawn-Prozesse), `test_a4_separate_ingress_module_instances_share_lock`, `test_a4_atomic_writes_use_distinct_tempfiles` und `test_a4_legacy_ingress_clear_waits_for_event_transaction`. Ereigniszähler vollständig, genau ein Kick, eindeutige temporäre Dateien und Löschung erst außerhalb der laufenden Transaktion.
- **Grenze:** Die Sperre schützt parallele Aufrufe; mehrere Zustandsdateien bilden keine gemeinsame absturzfeste Datenbanktransaktion. Ein Prozessabbruch zwischen einzelnen Schreibvorgängen ist kein hier geprüfter Exactly-once-Nachweis.

## A5 – Eigene deaktivierte JAR wieder aktivieren

- **Ursache:** Deaktivieren schrieb `plugins/GrimAC.jar.disabled`, Aktivieren suchte nur in `plugins-disabled/`.
- **Änderung:** Beide Orte prüfen und eine vorhandene JAR vor dem ersten Katalog-/Downloadaufruf wiederherstellen. Eigene `.jar.disabled` hat Vorrang; vorhandene aktive JAR bleibt erhalten.
- **Tests:** `test_a5_disable_enable_restores_own_jar_offline` und `test_a5_legacy_disabled_directory_restored_before_network` prüfen Originalbytes, beide Orte und Offlinebetrieb ohne Download.

## A6 – Installierte Version nur bei JAR-Ersatz aktualisieren

- **Ursache:** Das allgemeine Änderungsflag galt auch für Datastore-/Servernamen-Metadaten und setzte dennoch die installierte Version auf die Katalogversion.
- **Änderung:** Separates `jar_installed` erst nach erfolgreicher validierter JAR-Ersetzung setzen. Nur damit die installierte Version auf die ausgewählte Downloadversion ändern. Die bisherige Laufzeiterkennung einer zuvor unbekannten Version bleibt bestehen.
- **Tests:** A6-Tests prüfen reine Metadatenänderung, erfolgreichen JAR-Ersatz und fehlgeschlagenen Download bei gleichzeitiger Metadatenänderung. Nur der erfolgreiche Ersatz meldet die neue Version.

## A7 – Automatische Beta nur mit bestätigter Versionsübereinstimmung

- **Ursache:** Ein ungefiltertes Beta-Angebot wurde auch ohne Minecraft-Versionsübereinstimmung automatisch ausgewählt.
- **Änderung:** Automatische kompatible Beta nur bei `game_version_matched=True`. Bei explizit angefragter, aber nicht passender Minecraft-Version dienen Katalogtreffer ausschließlich der Information; vorhandene JAR bleibt erhalten und deklarierte Kompatibilität unbekannt.
- **Tests:** `test_a7_unmatched_beta_is_not_installed` fragt 1.99 an, während nur 1.20 angeboten wird: kein Download und unveränderte installierte Version. `test_a7_matched_beta_can_be_automatically_installed` prüft den positiven Fall.

## A9 – X-Ray-Restmengen im nächsten Poll verarbeiten

- **Ursache:** Snapshot wurde auf den Gesamtzähler gesetzt, obwohl höchstens 25 Funde je Block beziehungsweise `max_new` Funde verarbeitet waren.
- **Änderung:** Snapshot je Block nur um erfolgreich verbuchte Funde erhöhen. Unverarbeitete Blöcke/Dateien behalten ihre alten Werte; echte Zählerrücksetzungen bilden eine neue Basis.
- **Tests:** `test_a9_26_finds_survive_per_block_cap` liefert 25, dann 1, dann 0. `test_a9_max_new_retains_unprocessed_blocks_and_counter_resets` verarbeitet insgesamt 28 Funde mit `max_new=3` vollständig und prüft einen Zählerreset.

## A8 – Kickoptionen angebunden; Alert-Presets offen

- **Ursache:** `grim_kick_enabled` und `grim_kick_threshold` hatten keine Wirkung auf die Addon-Auswertung.
- **Änderung:** Nach einem validierten Grim-Verstoß prüft das Addon Schalter und absoluten VL-Schwellwert. Die Auswertung bleibt zusätzlich unter dem vorhandenen globalen Autokick-Hauptschalter und teilt den Spieler-Cooldown mit Kombinationskicks. Benutzerdefinierte Grim-Punishments werden nicht verändert.
- **Abweichung zur Auftragsannahme:** Paketstandard von `grim_kick_enabled` ist bereits `true` (auch in `config.yaml`); der globale Autokick-Schalter ist standardmäßig `false`. Deshalb bleibt das Standardverhalten ohne automatische Addon-Kicks erhalten, ohne Formular oder Paketdefaults zu ändern. Bei bereits aktivem globalem Autokick können die nun wirksamen VL-Optionen zusätzliche Kickentscheidungen auslösen.
- **Tests:** `test_a8_default_off_explicit_toggle_threshold_and_custom_punishments` prüft Standard aus, explizites Abschalten, Schwelle 19/20, Cooldown und unveränderte eigene Punishments. `test_a8_threshold_and_combination_share_player_cooldown` belegt keine doppelten Kicks aus beiden Wegen.
- **Offen:** Alert-Presets sind nicht angebunden. Sie betreffen Grim-Punishments; automatisches Umschreiben eigener Regeln wäre ein unerwünschter Eingriff. Ein zusätzlicher Addon-Alertpfad würde bei vorhandenen Grim-Alerts möglicherweise doppelte öffentliche Meldungen erzeugen. Die gewünschte Zuständigkeit und Wirkung muss zuerst geklärt werden; in diesem Auftrag keine neuen UI-Texte oder Schalter.

## Prüfung und Übernahme

- Windows / Python 3.12: `python tests/test_security_fix_e.py` – **23 Tests grün**; echte Windows-Prozesssperre einschließlich paralleler Spawn-Prozesse.
- Vorhandene Suite `tests/test_security.py` – **44 Tests grün**, ausgeführt mit `.hasec-tmp/run_security_retained.py`. Dieser lokale Runner behält temporäre Testverzeichnisse für HASEC auf; er ändert keine Testassertionen. `TEMP`/`TMP` zeigen ins lokale `.hasec-tmp/`.
- Erster neuer Prüflauf war rot wegen gleichzeitiger Windows-Ersetzungen; nach Serialisierung grün. Erster bestehender Prüflauf scheiterte am von HASEC bereitgestellten Browser-Konflikt; nach Auflösung grün.
- Kein vollständiger `bash tests/run.sh`-Lauf durch den Worker; diesen übernimmt HASEC. Linux-`flock`, Git-Bash-Aufruf und echter Minecraft-/RCON-/Downloadbetrieb wurden hier nicht separat ausgeführt. Downloads und RCON sind in den Regressionstests gezielt simuliert.
- `plugin_browser.py` enthielt einen vollständigen BaseMoved-Konflikt. Die Seite **Projekt (neuer Stand)** wurde bytegenau wiederhergestellt; sie bewahrt die parallelen Admin-Speicheränderungen. Keine verbleibende Fix-E-Änderung in dieser Datei. SHA256 der Projektseite: `b79b26085438a714e059adc9e919b168ce05a1538580d8d7b4c789db623669dd`.
- Keine Git-Schreibaktionen, keine Änderungen an `tmp_vr1o119`, keine Testbereinigung.

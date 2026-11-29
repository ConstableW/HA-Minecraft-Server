# fix-b: Backup, Restore und boolesche Optionen

Stand: 27.11.2026, Fortsetzung des unterbrochenen Laufs. Keine sichtbare UI-Änderung.
Pfade unten beziehen sich auf `minecraft-java/rootfs/usr/local/lib/ha-minecraft/`.
Zeilen beziehen sich auf den fertigen Stand; die frühere Fehlerstelle wird zusätzlich beschrieben.

## 1. Vanilla-Restore und Laufzeitwelt

- **Problem/Ursache:** Der frühere `sync_world_from_media` ließ vorhandene `/data`-Verzeichnisse stehen; `sync_world_to_media` konnte diese später über den Restore kopieren. Der übernommene Teilstand in `common.sh` enthielt bereits die Generationserkennung, aber `backup.sh` erzeugte noch keine Generation.
- **Änderung:** `backup.sh:277` schreibt vor dem Austausch eine neue persistente Generation unter `backups/.restore-generation`. `common.sh:375` prüft sie pro Laufzeitwelt. `common.sh:380` ersetzt veraltete Laufzeitwelten einschließlich entfernter Dateien/Dimensionen vollständig und bestätigt die Generation erst nach erfolgreichem Kopieren. `common.sh:404` verweigert den Rückweg veralteter Daten; auch der Import in `validate_world_selection` (`common.sh:340`) berücksichtigt die Generation. Der Marker bleibt für später ausgewählte Welten erhalten.
- **Tests:** Restore → Start-Sync → Rück-Sync erhält den Restore; alte Dateien/Dimensionen verschwinden. Wechsel Welt A → B → A → B erhält neue Spielstände, erneuter Restore invalidiert B wieder. Ein fehlgeschlagener Kopiervorgang erlaubt keinen Rück-Sync.
- **Restrisiko:** Der Austausch des gesamten Medienverzeichnisses ist keine transaktionale Dateisystemoperation. Ein Speicher-/I/O-Fehler kann einen teilweisen Restore hinterlassen; dieser meldet einen Fehler. Kein echter Minecraft-/HAOS-Neustart getestet. Ein gleichzeitig außerhalb des Controllers gestarteter Server ist nicht durch dessen Lebenszyklusverwaltung geschützt.

## 2. RCON-Fehler und Erfolgsmeldung

- **Problem/Ursache:** In `create_backup` wurden Fehler von `save-all flush`, `save-off` und Runtime-Sync bisher nur protokolliert; trotzdem entstanden Erfolgsmeldung und Erfolgsmarker.
- **Änderung:** `backup.sh:114` führt das Backup in einer Subshell mit lokalem EXIT-/Signal-Cleanup aus. Bei laufendem oder nicht nachweislich gestopptem Server sind aktiviertes RCON-Speichern und Passwort erforderlich (`backup.sh:153`). Erst `save-off`, dann `save-all flush`, damit während des Flush/Snapshots keine automatischen Schreibvorgänge wieder beginnen. Fehler dieser Befehle sowie Sync-/TAR-Fehler brechen ab. `save-on` wird im Cleanup auch nach Fehler/Signal versucht; bei Fehler auf dem Erfolgsweg erfolgt ein weiterer Versuch im Cleanup. Archivveröffentlichung und Erfolgsmarker folgen erst nach erfolgreichem `save-on` (`backup.sh:174`).
- **Best guess:** Live-Backups bei deaktiviertem RCON oder deaktiviertem Backup-Speichern werden abgewiesen, statt still inkonsistent zu sichern. Ein Offline-Backup nutzt den Prozesszustand des Controllers; bei eigenständigem Aufruf gilt nur `pgrep -x java` mit Status 1 als Offline-Nachweis (`backup.sh:93`). Fehlendes/defektes `pgrep` ist kein Offline-Nachweis. Restore verlangt ebenfalls einen gestoppten Server.
- **Tests:** Fehlerstub für jeden RCON-Befehl; fehlgeschlagener TAR-Aufruf und Runtime-Sync; TERM-Signal; korrekte Befehlsfolge im Erfolgsfall; sicherer Offline-Fall; deaktiviertes Speichern; Offline-Probe mit Status 0/1/2. Fehler erzeugen keinen neuen Erfolgsmarker und geben die Sperre frei.
- **Restrisiko:** Bei dauerhaft unerreichbarem RCON kann `save-on` technisch nicht garantiert werden; der Fehler wird ausdrücklich gemeldet und der Aufruf scheitert. SIGKILL/Stromausfall erlauben keinen Cleanup. Erfolg des RCON-CLI wird über dessen Exitcode bewertet. Prozessprüfung und Snapshot sperren keinen fremden Serverstarter.

## 3. Boolesches false

- **Problem/Ursache:** `opt` verwendete zuvor jq `//` und `-e`: `false` wurde zum Default beziehungsweise trotz gültiger Ausgabe als Fehler behandelt.
- **Änderung:** Übernommenen Fix in `common.sh:141` geprüft und beibehalten: Default nur bei fehlendem/null-Wert, ohne `-e`; `bool_opt` (`common.sh:151`) propagiert echte jq-Fehler. Alle Shell-Dateien in L geprüft; dort gibt es keine weitere betroffene Optionsabfrage. Das `jq -e` in `ensure_json_array_file` prüft absichtlich ein Prädikat. Die gelesenen Controller-Abfragen nutzen sonst Strings/Zahlen beziehungsweise `false` als Default und benötigen hierfür keine Änderung; Controller blieb unverändert.
- **Tests:** false gegen Default true, true gegen Default false, fehlend, null, fehlende Optionsdatei, 0, leerer String und ungültiges JSON; bestehender EULA-false-Shelltest.
- **Restrisiko:** Keine vollständige Options-/Schema-Validierung ergänzt; ungültige boolesche Werte werden weiterhin abgewiesen.

## 4a. Unsichere TAR-Archive – Verdacht bestätigt

- **Problem/Ursache:** Die bisherige `tar -tzf | awk`-Prüfung untersuchte nur Pfadnamen, keine Linktypen/Ziele. Ein unauffälliger Linkname konnte auf einen Pfad außerhalb des Restore-Verzeichnisses zeigen.
- **Änderung:** `validate_backup_archive` (`backup.sh:198`) prüft vor dem Entpacken alle Einträge mit Python `tarfile`: nur reguläre Dateien/Verzeichnisse, keine absoluten Pfade oder `..`-Komponenten. Symbolische und harte Links sowie Spezialdateien werden vollständig abgewiesen. Reservierte Top-Level-Pfade `backups` und `restore-conflicts` sind ebenfalls verboten, damit Archive weder Sperre/Backups noch Staging überschreiben. Der ursprüngliche Restore öffnete nach der Prüfung erneut den veränderbaren Originalpfad (vor Lauf 5: backup.sh:237/245); damit war ein Archivaustausch möglich. Jetzt erstellt `backup.sh:253` eine private Archivkopie in einem mktemp-Verzeichnis unter backups (umask 077). Prüfung (`backup.sh:256`) und Extraktion (`backup.sh:264`) verwenden ausschließlich diese Kopie. Kopierfehler brechen vor Nutzdatenänderungen ab; EXIT-/Signal-Cleanup entfernt die Kopie und gibt die Sperre unter Erhalt des Fehlerstatus frei. Entpackt wird in ein separates neues `mktemp`-Verzeichnis. Neue Backups schließen `restore-conflicts` aus.
- **Best guess:** Keine Auswertung menschenlesbarer `tar -tv`-Spalten und keine GNU-spezifischen Extraktionsoptionen. Python ist bereits im Dockerfile installiert. Anders als im Auftragskontext beschrieben verwendet das aktuelle Dockerfile `apt-get` mit GNU-Werkzeugen, nicht Alpine; BusyBox wurde nicht ausgeführt. Die Lösung benötigt keine neue Image-Abhängigkeit.
- **Tests:** Absolute und traversierende Namen, symbolischer Link, harter Link, FIFO, reservierte Verzeichnisse, defektes/leeres Archiv. Ablehnung geschieht vor Änderung bestehender Nutzdaten. Gültige Namen mit Leerzeichen/Unicode werden restauriert; Zeilenumbrüche werden strukturiert validiert.
- **Restrisiko:** Auch harmlose Links werden bewusst abgewiesen. Ältere Archive mit `restore-conflicts` werden abgewiesen. Keine Größen-/Entpackquoten ergänzt. Die private Kopie braucht zusätzlich Platz in Größe des komprimierten Archivs; Platzmangel führt zum Abbruch. Änderungen am Original nach dem Kopieren beeinflussen Prüfung/Extraktion nicht. Prozesse mit derselben UID oder Root-Rechten können weiterhin private Dateien manipulieren; dagegen schützen Dateirechte nicht. SIGKILL/Stromausfall können Kopie und Sperre hinterlassen.

## 4b. Parallele Zugriffe – Verdacht bestätigt

- **Problem/Ursache:** `create_backup` und `restore_backup` hatten keine gemeinsame Sperre.
- **Änderung:** Beide erwerben atomar `backups/.operation-lock` per `mkdir` (`backup.sh:106`); EXIT/INT/TERM/HUP geben die eigene Sperre frei. Der zweite Aufruf scheitert mit verständlicher Meldung. Ein abgewiesener Aufruf entfernt die fremde Sperre nicht. `flock` ist nicht ausdrücklich im Image installiert; `mkdir` benötigt keine weitere Abhängigkeit.
- **Tests:** Während eines Backups und während eines Restores werden jeweils ein weiteres Backup und ein Restore aufgerufen und abgewiesen. Die Tests erzwingen den Zeitpunkt über den TAR-Stub, ohne zeitabhängiges Warten. Erfolgs-, Fehler- und Signalpfade geben die Sperre frei.
- **Restrisiko:** SIGKILL/Stromausfall kann eine verwaiste Sperre hinterlassen. Keine automatische Übernahme, da eine vermeintlich veraltete Sperre auch einen noch laufenden Vorgang schützen kann. Nach Prüfung, dass kein Backup/Restore mehr läuft, kann das leere Sperrverzeichnis entfernt werden. Direkte administrative Dateiänderungen verwenden diese Sperre nicht.

## Validierung und Umfang

- `python tests/test_fix_b_backup.py`: **14 Tests erfolgreich**, einschließlich Unterfällen. Lokal mit Git-Bash über `FIX_B_BASH`, jq 1.7.1 und einer python3-Startdatei ausschließlich unter `.hasec-tmp/bin`; kein Neuinstallieren der Projektabhängigkeiten.
- `bash -n` für `backup.sh` und `common.sh`: erfolgreich.
- Betroffener Shell-Teil von `tests/run.sh` bis vor den Python-Suiten: erfolgreich (Backup, Log-Ausschluss, Rotation, Optionen/Speicher). Lokaler Runner `.hasec-tmp/run_existing_shell.py` passt nur ROOT/Temp-Pfade an, lässt die Bereinigung HASEC und stellt den kontrolliert gestoppten Server dar. Assertions bleiben unverändert. `tests/run.sh` selbst bleibt unverändert.
- Erster Testlauf scheiterte an Windows-Laufwerkspfaden, die GNU tar als Remote-Host deutete; Testpfade werden jetzt mit `cygpath` umgesetzt. Anschließend alle 14 Tests erfolgreich. Kein vollständiger Prüflauf; diesen übernimmt HASEC. Neue Testdatei muss dabei separat aufgerufen oder über Test-Discovery gefunden werden, da `tests/run.sh` nicht geändert werden durfte.
- Keine Tests auf HAOS/Alpine/BusyBox oder mit echtem Minecraft/RCON. Keine UI-, Controller-, README-, CHANGELOG- oder config.yaml-Änderung.

Geänderte Ergebnisdateien: `backup.sh`, übernommener Teilstand `common.sh`, `tests/test_fix_b_backup.py`, dieser Bericht und `docs/arbeitsstand/ord-hassos-fix-b.md`.

Vorschlag für CHANGELOG: „Vanilla-Restores bleiben beim Neustart erhalten; Backup bricht bei fehlender konsistenter Sicherung ab; boolesche false-Optionen bleiben erhalten; Backup/Restore sperren konkurrierende Aufrufe und weisen unsichere Archive ab.“

## Erneute Verifikation – Lauf 4 (27.11.2026)

Der übernommene Code wurde gelesen und unverändert bestätigt. Erneut ausgeführt:

- `python tests/test_fix_b_backup.py`: 14/14 erfolgreich (12,192 s), keine übersprungenen Tests.
- `bash -n` für backup.sh und common.sh: erfolgreich; beide Dateien haben LF-Zeilenenden.
- `python .hasec-tmp/run_existing_shell.py`: bestehender Shell-Teil aus tests/run.sh erfolgreich, mit denselben oben dokumentierten lokalen Anpassungen; Assertions unverändert.
- jq fehlte lokal und wurde ausschließlich nach `.hasec-tmp/bin` geladen; keine Projektabhängigkeiten installiert. Keine Testreste bereinigt.
- Vollsuite und echter HAOS-/Minecraft-Betrieb bleiben HASEC bzw. der Betriebsprüfung vorbehalten. Neue Testdatei weiterhin separat aufrufen.

SHA-256 des in Lauf 4 geprüften Codes (kein Git-Verzeichnis in dieser Arbeitskopie):

- `minecraft-java/rootfs/usr/local/lib/ha-minecraft/backup.sh`: `2d70c6462ffab6921f39afa1042b5b5687855d850d22523a519cb7e0e32e8944`
- `minecraft-java/rootfs/usr/local/lib/ha-minecraft/common.sh`: `064ce39e8c2e22b099cc08bc7946a4160801eee4e3cd31f772eeebbc9357b02b`
- `tests/test_fix_b_backup.py`: `957946270c96bae3744b88b6421f86aafb71313176b9ba84cd194d40c314ace6`

## TOCTOU-Korrektur und Verifikation – Lauf 5 (27.11.2026)

Die Aussage aus Lauf 4 „unverändert bestätigt“ war unvollständig: Der dort als Restrisiko dokumentierte Archivaustausch blieb eine offene Sicherheitslücke. Diese Fortsetzung behebt sie wie in 4a beschrieben.

- Neue Regression: Nach erfolgreicher Validierung überschreibt ein Hook das Original mit einem Archiv mit anderen Weltdaten und verbotenem backups-Eintrag. Der Restore muss dennoch ausschließlich die geprüften ursprünglichen Weltdaten restaurieren. Ohne Fix rot, mit Fix grün; kein zeitabhängiges Warten.
- Neue Fehlerregression: Kopieren schlägt fehl; Nutzdaten/Restore-Generation bleiben unverändert, private Kopie/Sperre werden freigegeben. Ohne Fix rot, mit Fix grün.
- Neue Signalregression: TERM während Extraktion lässt Nutzdaten unverändert und gibt private Kopie/Sperre frei.
- `python tests/test_fix_b_backup.py`: **17/17 erfolgreich**, 14,665 s; keine übersprungenen Tests. Git-Bash über FIX_B_BASH, jq 1.7.1 und python3-Wrapper unter .hasec-tmp/bin.
- `bash -n` für backup.sh und common.sh erfolgreich.
- `python .hasec-tmp/run_existing_shell.py`: bestehende Shell-Tests erfolgreich. Wie zuvor nur ROOT/Temp/Offline-Probe angepasst; Testbereinigung deaktiviert, Ausgabe ebenfalls innerhalb .hasec-tmp. Keine Änderung an tests/run.sh.
- Vollsuite, echtes HAOS/Minecraft und BusyBox nicht ausgeführt; Vollprüfung übernimmt HASEC. Testreste nicht bereinigt.
- In Lauf 5 geändert: backup.sh, tests/test_fix_b_backup.py, dieser Bericht, docs/arbeitsstand/ord-hassos-fix-b.md. common.sh aus dem Vorgänger unverändert erhalten.

SHA-256 des jetzt geprüften Stands (ersetzt für diese Dateien den historischen Nachweis aus Lauf 4):

- backup.sh: `1544d995e41ceb464ea10fc6caa24b5e8204830cee4bf893d1dd118f2a49b8d7`
- common.sh: `064ce39e8c2e22b099cc08bc7946a4160801eee4e3cd31f772eeebbc9357b02b`
- tests/test_fix_b_backup.py: `551a1c66e78db5681d44c4febf1afff2df3c2315ae710af4709070cc5ff4ff0b`

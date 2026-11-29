# Fix D – Testeinbindung, Testimporte und Optionskonsistenz

Stand: 27.11.2026, Fortsetzung Lauf 2. L bezeichnet `minecraft-java/rootfs/usr/local/lib/ha-minecraft`, C den Controller `minecraft-java/rootfs/usr/local/bin/ha-minecraft`.

## 1. Fehlende Testsuiten (mittel)
- **Problem/Ursache:** Der bisherige Runner führte ab `tests/run.sh:64` vier Python-Dateien ausdrücklich auf. `test_challenge_bridge.py` und `test_world_manager.py` fehlten; auch die inzwischen vorhandenen `test_fix_b_backup.py` und `test_fix_c.py` müssen laufen.
- **Änderung:** `tests/run.sh:70` und `:74` führen alle `tests/test_*.py` und `tests/test_*.sh` jeweils in separaten Prozessen aus. Das erhält auch skriptbasierte Suiten ohne unittest-Klassen. `set -e` lässt Fehler weiterhin den Runner abbrechen; nullglob verhindert Aufrufe nicht existierender Shell-Dateien.
- **CI:** `.github/workflows/validate.yml:25` ruft den Runner bereits auf. Nur die explizite Installation von `python3-yaml` in Zeile 15 wurde ergänzt. `validate_config.py` bleibt als gesonderter CI-Schritt erhalten.
- **Test:** Dateiinventar und Muster ergeben neun Python-Suiten. Aufruf `bash tests/run.sh` versucht, aber schon der Bash-Start scheitert unter Windows mit `Bash/E_ACCESSDENIED` (Exit 1). Keine Aussage über einen grünen Gesamtlauf; HASEC-Selbsttest/Linux-CI muss den Shell-Teil bestätigen.
- **Restrisiko:** Neue Suiten müssen dem Namensmuster entsprechen und direkt ausführbar sein. Linux-Shell-/CI-Ausführung lokal ungeprüft.

## 2. Portable Pfade und laute Importfehler (gering)
- **Problem/Ursache:** Dateibasierte Testimporte machten Geschwistermodule nicht zuverlässig erreichbar. Produkt-Fallbacks verdeckten Importfehler; dadurch wurde beispielsweise `locotopia` statt des registrierten Ordners `Locotopia` verwendet. Zusätzlich passen feste POSIX-Pfadstrings nicht zu nativen Windows-Pfaden.
- **Änderung:** `tests/test_security.py:25` ergänzt L im Suchpfad und importiert `options_config`, `world_manager`, `security` und `plugin_browser` regulär. Abhängigkeiten werden vor den Produktmodulen importiert, sodass deren Importfehler nicht in deren Fallbacks verschwinden. Der Identitätstest ab Zeile 40 prüft die tatsächlich verwendeten Module. Die Erwartungen ab Zeile 85 verwenden `str(Path(...))`.
- **Übernahmekonflikt:** Die Arbeitskopie enthielt zwei vollständige Versionen mit Konfliktmarkern. Die zusätzlichen PluginBrowserPermissionsTests des neueren Projektstands wurden vollständig bewahrt und mit den strengeren Importen kombiniert. Keine Produktdatei wurde dafür geändert.
- **Test:** `python -B tests/test_security.py`: 44 Tests erfolgreich, keine übersprungen. Zusätzliche In-Memory-Probe mit absichtlich fehlschlagendem `world_manager`-Import: `ModuleNotFoundError` verlässt den Testimport wie erwartet.
- **Restrisiko:** Die existierenden optionalen PyYAML-Skips einzelner Security-Tests bleiben erhalten; der neue Konsistenztest scheitert bei fehlendem PyYAML ausdrücklich, und CI installiert es. Keine Änderung der Produkt-Fallbacks.

## 3. Dreifache Optionsdefinitionen (mittel)
- **Problem/Ursache:** `minecraft-java/config.yaml:31` (options), `:113` (schema) und `L/options_config.py:131` (PACKAGED_DEFAULTS) können unabhängig auseinanderlaufen.
- **Änderung:** Neuer `tests/test_options_consistency.py:29` prüft öffentliche Default-Schlüssel, erforderliche Schema-Schlüssel, Defaultwerte samt exaktem Python-Typ (bool ist nicht int), unterstützte Schemaformen, Enumwerte und Zahlengrenzen. Fehlermeldungen nennen die betroffene Option. Fehlendes PyYAML ist ein erklärter Importfehler, kein stilles Überspringen.
- **Bewusste Ausnahmen:** `worlds` und `level_name` sind interne Weltverwaltungswerte ohne Supervisor-Feld. Optionale Schemafelder dürfen ohne Default existieren. Runtime-only Defaults sind nur bei optionalem Schema oder den beiden ausdrücklich genannten internen Feldern erlaubt (aktuell etwa `autopause_timeout_seconds`). Unbekannte Schemaformen erfordern eine ausdrückliche Testerweiterung.
- **Test:** `python -B tests/test_options_consistency.py`: vier Tests erfolgreich. Sechs zusätzliche In-Memory-Mutationen wurden jeweils erkannt: anderer Default, falscher Typ, fehlender Schemaschlüssel, fehlender Runtime-Default, unpassender Enumwert und verletzte Zahlengrenze. Produktdateien wurden dabei nicht verändert.
- **Ergebnis/Restrisiko:** Keine echte Abweichung gefunden; config.yaml und options_config.py bleiben unverändert. Der Test prüft Definitionskonsistenz und Defaultgültigkeit, nicht sämtliche Laufzeitvalidierung beliebiger Benutzereingaben. Die bewusst erlaubten optionalen Felder sind keine vollständige Liste aller vom Controller konsumierten Optionen.

## 4. Standardversion LATEST (gering)
- **Problem/Ursache:** `minecraft-java/config.yaml:35` und `L/options_config.py:135` setzen LATEST. C:576 liest die Option mit demselben Fallback und exportiert sie in C:645 als VERSION. Der Selektor legt keine konkrete Minecraft-Version fest.
- **Risiko:** Zu unterschiedlichen Zeitpunkten können Installationen andere Versionen auflösen. Neue Hauptversionen können Weltformate und Plugin-Kompatibilität verändern; ein Rückwechsel kann inkompatibel sein. Ein festes Container-Tag allein fixiert den Minecraft-Selektor nicht.
- **Entscheidung:** LATEST beibehalten. Ein pauschaler Versionspin wäre ohne Bestands-/Weltmigration nicht risikoarm: Laufzeitdefaults füllen fehlende Werte (`with_packaged_defaults`, L/options_config.py:299), und die Persistenz-Zusammenführung vergleicht Werte mit PACKAGED_DEFAULTS (`merge_persistent_defaults`, Zeile 270). Geänderte Defaults können deshalb das Verhalten bestehender Konfigurationen verändern. Eine konkrete allgemein kompatible Ersatzversion ist durch diese Aufgabe nicht belegt.
- **Test/Beleg:** Quellpfad von config.yaml über PACKAGED_DEFAULTS bis VERSION gelesen; Konsistenztest bestätigt übereinstimmende Voreinstellungen. Keine echte Serverinstallation oder Weltmigration ausgeführt.
- **Änderungsvorschlag:** Separat eine getestete feste Version für Neuinstallationen wählen; bestehende effektive Versionen bei einer Migration bewahren und Versionswechsel bewusst mit Backup und Plugin-Prüfung durchführen. Erst nach solcher Absicherung Defaults und begleitende README/CHANGELOG aktualisieren.
- **Restrisiko:** LATEST bleibt beweglich; diese Aufgabe beseitigt dieses Betriebsrisiko ausdrücklich nicht.

## Umfang und Prüfung
Geändert beziehungsweise neu: `tests/run.sh`, `.github/workflows/validate.yml`, `tests/test_security.py`, `tests/test_options_consistency.py`, dieser Bericht sowie die ausdrücklich verlangte Fortschrittsdatei `docs/arbeitsstand/ord-hassos-fix-d.md`.

Die vier Code-/CI-Dateien wurden byteweise geprüft: keine CR-Bytes, reine LF-Zeilenenden. Python/PyYAML waren vorhanden; keine Installation. Temporäre Testdaten lagen unter `.hasec-tmp/`, Bytecodeerzeugung war deaktiviert; keine separate Bereinigung. Es wurden keine Git-Schreibaktionen ausgeführt. Die Arbeitskopie besitzt keine Git-Metadaten, daher war kein Git-Diff möglich.

Der Restordner `tmp_vr1o119` existiert und blieb bewusst unberührt. README, CHANGELOG, config.yaml, Produktcode, andere bestehende Tests und Graphify-Dateien blieben unverändert.

## Nacharbeit: Offline-Backup-Fixture
Der HASEC-Selbsttest erreichte den bestehenden Backup-Smoke-Test und scheiterte mit „Cannot create consistent live backup without RCON saving enabled“. Die Fixture hatte keinen Server gestartet, aber auch die Controller-Schnittstelle `server_is_running` nicht definiert. Dadurch fiel `backup_server_offline` (`L/backup.sh:95`) auf die hostweite Java-Prozessprüfung zurück; ein fremder Java-Prozess oder eine nicht verfügbare Prozessprüfung kann die Offline-Annahme verhindern.

`tests/run.sh:53` definiert jetzt ausdrücklich `server_is_running() { return 1; }` für diese Offline-Fixture, analog zur vorhandenen Fix-B-Suite. Archiv-, Log-Ausschluss- und Rotationsprüfungen bleiben vollständig erhalten. Der Produktcode und seine RCON-Schutzprüfung bleiben unverändert; die automatisch eingebundene Fix-B-Suite prüft weiterhin Live-/Offline-Zustände und RCON-Fehler getrennt.

Erneute lokale Prüfung: `bash tests/run.sh` scheitert weiterhin bereits beim Windows-Bash-Start mit `Bash/E_ACCESSDENIED` (Exit 1). Ein erfolgreicher Gesamtlauf ist daher noch durch HASEC zu bestätigen. `tests/run.sh` hat weiterhin reine LF-Zeilenenden.

## Nacharbeit: stdin im Prüflauf
Laut HASEC-/Architect-Rückmeldung scheiterten alle 17 Fix-B-Tests mit `OSError: [WinError 6]` in `subprocess.run` beim Übernehmen von `STD_INPUT_HANDLE`. Im konsolenlosen Windows-Prüflauf war die geerbte Standardeingabe ungültig. Der Helfer `shell()` in `tests/test_fix_b_backup.py:53` erbt stdin; seine Shell-Kommandos werden als Argument übergeben und benötigen keine interaktive Eingabe.

Beide Suite-Aufrufe in `tests/run.sh` öffnen jetzt stdin ausdrücklich mit `< /dev/null`. Damit erhalten Python-/Shell-Suiten und deren Kindprozesse eine gültige, nicht interaktive Standardeingabe. Keine Assertion oder Suite wurde entfernt, abgeschwächt oder übersprungen; `test_fix_b_backup.py` bleibt unverändert.

Gezielte Prüfung: `subprocess.run(['bash', 'tests/run.sh'], stdin=subprocess.DEVNULL, capture_output=True)` erneut ohne Konsoleneingabe aufgerufen. Lokal scheitert weiterhin bereits der Bash-Start mit `Bash/E_ACCESSDENIED`, Exit 1. Deshalb ist die Wirksamkeit gegen den im HASEC-Lauf beobachteten WinError 6 noch durch dessen erneuten Selbsttest zu bestätigen. Byteprüfung des Runners: 0 CR-Bytes (LF).

## Verifikation Lauf 3 (27.11.2026)
Der tatsächliche übernommene Stand wurde erneut geprüft; weitere Codeänderungen waren nicht erforderlich. `python -B tests/test_security.py` bestand mit 44 Tests, `python -B tests/test_options_consistency.py` mit vier Tests (beide Exit 0, keine Skips). Alle Aufrufe erhielten `subprocess.DEVNULL` als stdin; TEMP/TMP lagen unter `.hasec-tmp/`, Bytecode war deaktiviert.

`bash tests/run.sh` scheiterte vor Skriptstart mit `Bash/E_ACCESSDENIED` (Exit 1). Der vollständige Runner und insbesondere die stdin-Vererbung an Fix-B-Kindprozesse bleiben daher durch HASEC zu bestätigen. Die vier Code-/CI-Dateien enthalten jeweils 0 CR-Bytes. `tmp_vr1o119` ist vorhanden und wurde nicht geöffnet oder verändert. In Lauf 3 wurden nur dieser Bericht und die Arbeitsstanddatei ergänzt; keine Installationen, Bereinigungen oder Git-Schreibaktionen.

## Verifikation Lauf 5 (27.11.2026)
Der tatsächliche Stand wurde nach dem abgebrochenen Lauf 4 geprüft. Die Implementierung ist vollständig vorhanden; weitere Codeänderungen waren nicht erforderlich. Erneut bestanden 44 Security-Tests und vier Optionskonsistenztests (Exit 0, keine Skips). Die Aufrufe erhielten gültiges stdin über subprocess.DEVNULL; TEMP/TMP/TMPDIR lagen unter .hasec-tmp/, Bytecode war deaktiviert.

Der Aufruf bash tests/run.sh scheiterte vor Skriptstart mit Bash/E_ACCESSDENIED (Exit 1). Ein erfolgreicher Gesamtlauf sowie die Wirksamkeit der stdin-Umleitung im HASEC-Prüflauf sind weiterhin nicht lokal bestätigt. Discovery erfasst neun Python-Suiten. Alle vier Code-/CI-Dateien haben 0 CR-Bytes. tmp_vr1o119 blieb unberührt. Lauf 5 ergänzt ausschließlich die beiden Auftragsdokumente; nächster Schritt ist der HASEC-Selbsttest.

## Nacharbeit Lauf 6: Bash für Python-Kindprozesse
Der übernommene Runner enthielt noch keine Bash-Pfadweitergabe. `tests/test_fix_c.py:44` verwendet HA_TEST_BASH, `tests/test_fix_b_backup.py:18` dagegen FIX_B_BASH. Ohne diese Variablen starten beide per Namen bash; unter Windows kann die ausführbare Datei aus System32 (WSL) statt der laufenden Git Bash ausgewählt werden.

`tests/run.sh` exportiert vor der Discovery jetzt HA_TEST_BASH aus dem aktuellen BASH-Pfad sowie FIX_B_BASH mit demselben Default. Eine explizite FIX_B_BASH-Auswahl bleibt wirksam. Unter MSYS/Cygwin liefert cygpath -m einen für natives Windows-Python verwendbaren Pfad; auf Linux bleibt der Bash-Pfad unverändert. Die bestehenden Fix-B-/Fix-C-Tests wurden nicht verändert.

Prüfung Lauf 6: 44 Security-Tests und vier Konsistenztests bestanden ohne Skips. Neun Python-Suiten werden vom Muster erfasst. Alle vier Code-/CI-Dateien enthalten null CR-Bytes. Der lokale Aufruf bash tests/run.sh scheitert weiterhin vor Skriptstart mit Bash/E_ACCESSDENIED (Exit 1). Restrisiko/offene Verifikation: Die neue Pfadweitergabe, einschließlich cygpath unter Git Bash, muss durch den HASEC-Selbsttest bestätigt werden. Die Änderung behebt die Interpreterauswahl in Kindprozessen; sie ersetzt keine funktionierende Bash zum Starten des Runners. tmp_vr1o119 blieb bewusst unberührt.

## Verifikation Lauf 7 (27.11.2026)
- Übernommenen Implementierungsstand geprüft; keine weitere Codeänderung erforderlich. Discovery erfasst neun Python-Suiten, CI führt den Runner aus und installiert python3-yaml. Die Bash-Pfadweitergabe für Fix B/C ist enthalten.
- `python -B tests/test_security.py`: 44 Tests bestanden; `python -B tests/test_options_consistency.py`: vier Tests bestanden. Beide Exit 0, keine Skips; stdin=DEVNULL, Bytecode deaktiviert, TEMP/TMP/TMPDIR unter `.hasec-tmp/fix-d-run7`.
- `bash tests/run.sh`: Exit 1 vor Skriptstart, `Bash/E_ACCESSDENIED`. Der über PATH ausgewählte Windows-Systemstarter ist lokal nicht ausführbar. jq ist nun im Prozess-PATH auffindbar; seine Verwendung durch den Runner wurde deshalb noch nicht lokal bestätigt. Nächster Schritt: HASEC-Selbsttest mit dessen Git Bash, insbesondere Fix-B-Boolean-Test und Bash-Pfadweitergabe.
- Vier Code-/CI-Dateien byteweise geprüft: jeweils 0 CR-Bytes. `tmp_vr1o119` existiert und blieb bewusst unberührt. Keine Installation, separate Bereinigung oder Git-Schreibaktion. In Lauf 7 ausschließlich die beiden Auftragsdokumente ergänzt.
- hasec-erfahrung: E1 angewendet; E2 nicht erforderlich (Python vorhanden), E3/E4 fachlich unpassend. Keine neue verallgemeinerbare Erkenntnis.

## Abschluss (27.11.2026, Architect)
- HASEC-Prüflauf `bash tests/run.sh` vollständig grün: Shell-Tests sowie alle neun Python-Suiten (u. a. test_fix_b_backup 17, test_fix_c 15, test_security 44, test_options_consistency 4). Auf dem Windows-Host wurden dafür jq 1.8.2 und jinja2 3.1.6 (pip --user für Git-Bash-python3) installiert.
- Prüfer-Befund nachgezogen: `.github/workflows/validate.yml:15` installiert jetzt zusätzlich `python3-jinja2`, weil `tests/test_fix_c.py:223` und `:266` Jinja2 ohne Skip importieren. Restrisiko: CI-Lauf auf GitHub selbst noch nicht beobachtet.

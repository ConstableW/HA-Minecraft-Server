# Fix F – Weltwechsel, Papierkorb und Export

## Umfang

W1–W4 und W6 umgesetzt. W5 und W7 bewusst nicht umgesetzt. Keine Änderungen an
Knöpfen, Feldern, Reitern oder Layout; Fehler erscheinen über den vorhandenen
Meldungsweg. Anticheat, Admin-Speichern und Backup-Skripte unverändert.

## W1 – Aktive Auswahl erst nach Freigabe und Stop

**Ursache:** Registrierung mit Sofort-Aktivierung änderte die Optionen vor der
Controller-Freigabe. Auch normale Wechsel setzten das Ziel vor dem Stop; eine
weitere Freigabeprüfung konnte anschließend abbrechen. Der Löschschutz kannte
nur die Options-ID.

**Änderung:** `create_world` registriert ausschließlich. Der Controller prüft die
Freigabe einmal, validiert das Ziel ohne Schreiben, stoppt die bisherige Welt,
erstellt gegebenenfalls das Pflichtbackup und übernimmt erst dann die Auswahl.
Bei Ablehnung bleibt die bisherige Auswahl erhalten. Der Controller schreibt
vor dem Start `.runtime-world.json` mit Ordner und Servertyp; Papierkorb und
Export werten diesen von den Optionen unabhängigen Nachweis aus. Ohne Nachweis
dient `level-name` aus `server.properties` als konservativer Upgrade-Fallback.

Welt-POST und Controller-Wechsel teilen die Verzeichnissperre
`RUNTIME_DATA_DIR/.ha-world-operation-lock`. Der POST lädt Optionen nach dem
Sperren neu. Vor dem Einreihen einer Aktivierung gibt er die Sperre frei, damit
der Controller den eigenen Auftrag nicht ablehnt. Fehlerpfade geben sie in
`finally` beziehungsweise nach dem Controller-Aufruf frei.

**Tests:**

- `test_rejected_immediate_activation_keeps_active_world`
- `test_switch_stops_before_committing_target_and_checks_guard_once`
- `test_running_world_cannot_be_deleted_with_stale_options`
- `test_upgrade_fallback_protects_level_name`
- `test_shared_lock_blocks_controller_and_ui_file_actions`
- `test_activation_request_releases_lock_before_controller_can_consume`

**Nutzerverhalten:** Eine abgelehnte Sofort-Aktivierung lässt die neue Welt
registriert, die bisherige Welt bleibt ausgewählt und löschgeschützt.

## W2 – Zusammengehörige Weltteile in den Papierkorb

**Ursache:** Nur der Medien-Hauptordner wurde verschoben. Separate Dimensionen
und alte Vanilla-Laufzeitkopien konnten zurückbleiben und wieder importiert werden.

**Änderung:** Hauptordner, `_nether`, `_the_end` und zugehörige Laufzeitordner
werden unter einem gemeinsamen Papierkorbordner gesichert, getrennt nach
`media` und `runtime`. Ein vorab geschriebener Tombstone unter `.deleted-worlds`
entwertet die alte Laufzeitkopie. `validate_world_selection` importiert sie nicht
mehr; `sync_world_from_media` sichert auch nachträglich verbliebene Laufzeitreste
im Papierkorb und entfernt den Tombstone erst nach erfolgreicher Vorbereitung.
Fehlgeschlagene Verschiebungen werden rückgängig gemacht; schlägt auch die
Rücknahme fehl, enthält die Fehlermeldung den Sicherungspfad. Die Registrierung
wird nur nach vollständigem Verschieben entfernt.

**Tests:**

- `test_trash_moves_dimensions_and_runtime_and_prevents_resurrection`
- `test_partial_trash_failure_restores_world_parts`
- `test_paper_runtime_alias_moves_link_without_traversing`

**Nutzerverhalten:** Löschen bewahrt alle zugehörigen Daten im Papierkorb.
Eine erneute Registrierung desselben Namens holt keine alte Laufzeitwelt zurück.

## W3 – Vollständiger, konsistenter Export

**Ursache:** Export packte nur den Hauptordner und schrieb unmittelbar in das
sichtbare Zielarchiv, ohne die laufende Welt vorher zu sichern.

**Änderung:** Export enthält Hauptwelt und vorhandene separate Dimensionen.
Für die laufende Welt nutzt der POST den bestehenden `rcon_command`-Helfer:
`save-off`, `save-all flush`, Archivierung, anschließend in `finally` immer
`save-on`, auch bei RCON- oder Archivfehler. Bei Vanilla wird die aktuelle
Laufzeitkopie exportiert. Fehlendes oder fehlerhaftes RCON bricht ab. Das Archiv
wird zunächst als versteckte temporäre Datei geschrieben und erst nach
erfolgreicher Archivierung und Wiederaufnahme des Speicherns atomar umbenannt.

**Tests:**

- `test_export_contains_all_dimensions`
- `test_live_export_freezes_saves_and_uses_vanilla_runtime`
- `test_live_export_rejects_rcon_failure_and_always_resumes`
- `test_interrupted_export_has_no_partial_archive_and_resumes`

**Nutzerverhalten:** Entweder entsteht ein vollständiges Exportarchiv oder der
bestehende Meldungsweg zeigt den Fehler. Kein halbfertiges Downloadarchiv wird
veröffentlicht. Bei unbekanntem Laufzeittyp wird ein Neustart vor Live-Export verlangt.

## W4 – Pflichtbackup beim Weltwechsel

**Ursache:** Das Wechselbackup hing am Shutdown-Schalter; zusätzlich konnte der
Cooldown einen vermeintlich erfolgreichen Backup-Aufruf ohne Archiv beenden.

**Änderung:** Nach dem Stop und vor Übernahme der Zielwelt prüft der Controller
`BACKUP_ON_WORLD_SWITCH` unabhängig von `BACKUP_ON_SHUTDOWN`. Er verwendet den
bereits vorhandenen Aufruf `create_backup "world-switch" "true"` und umgeht
damit den Cooldown. Scheitert das Backup, bleibt die bisherige Welt ausgewählt
und der Server gestoppt. Kein zusätzlicher Shutdown-Backup-Aufruf während des
Weltwechsels. `backup.sh`, seine Sperre, Generationen und RCON-Fehlerbehandlung
bleiben unverändert; boolesche Werte nutzen weiterhin `bool_opt` aus Fix B.

**Tests (Shell-Integration aus der Python-Suite):**

- `test_world_switch_backup_ignores_shutdown_setting_and_cooldown`
- `test_failed_switch_backup_keeps_original_selection`
- Bestehende Fix-B-Suite einschließlich `test_boolean_options`.

**Nutzerverhalten:** Aktiviertes Wechselbackup erzeugt vor dem Wechsel ein
Archiv, auch bei deaktiviertem Shutdown-Backup und aktivem Cooldown. Ein
Backupfehler verhindert den Wechsel.

## W6 – Pfadgrenzen und Symlinks

**Ursache:** `resolve()` konnte einen Weltpfad außerhalb des Datenordners liefern.

**Änderung:** Aufgelöste Weltpfade müssen unterhalb des aufgelösten Datenordners
liegen. Aktivierung, Papierkorb und Exportziel lehnen Symlinks auch innerhalb
dieser Grenze ab. Die vom Controller erzeugten Paper-Aliase unter `/data` dürfen
beim Löschen ausschließlich auf den zugehörigen geprüften Medienordner zeigen;
verschoben wird der Link selbst, nicht sein Ziel über den Link.

**Tests:**

- `test_resolved_path_outside_root_is_rejected_even_without_symlinks`
- `test_mock_symlink_rejected_for_activation_delete_and_export_target`
- `test_real_external_symlink_is_rejected`
- `test_paper_runtime_alias_moves_link_without_traversing`

**Nutzerverhalten:** Unsichere Weltpfade werden mit Fehler abgelehnt.

## Prüfung und Grenzen

Gezielt ausgeführt mit Python und Git Bash; `HA_TEST_BASH` und `FIX_B_BASH`
zeigen auf Git Bash, temporäre Testdaten liegen unter `.hasec-tmp/`:

| Befehl | Ergebnis |
| --- | --- |
| `python tests/test_fix_f_worlds.py` | 18 Tests, 17 bestanden, 1 Skip |
| `python tests/test_fix_b_backup.py` | 17 bestanden |
| `python tests/test_fix_c.py` | 15 bestanden |
| `python tests/test_world_manager.py` | 5 bestanden |
| `python tests/test_admin_save_atomic.py` | 11 bestanden |
| `python tests/test_admin_grouped.py` | 12 bestanden |

Der echte Symlink-Test wird unter Windows wegen fehlender Rechte übersprungen.
Die gemockten Symlink- und Resolve-Tests laufen immer. Syntax von Python und
Shell geprüft. `tests/run.sh` entdeckt die neue Suite bereits über `test_*.py`;
keine Änderung am Runner erforderlich. Den vollständigen Prüflauf führt HASEC aus.

Zusätzlicher Rot-Beleg in Lauf 2: Gezieltes Wiedereinsetzen der vorzeitigen
Aktivierung, des alleinigen Hauptordner-Papierkorbs, des Exports ohne Dimensionen,
der fehlenden Pfadgrenze beziehungsweise Entfernen des Backup-Force-Parameters
ließ jeweils den zugehörigen Regressionstest fehlschlagen. Dies war ein
Mutationstest in isolierten Modulen/Testkopien, kein Checkout eines früheren Stands.

Kein echter Minecraft-/Home-Assistant-Betrieb geprüft. Der Laufzeitnachweis ist
bewusst konservativ: Nach unerwartetem Prozessende kann eine Welt bis zum
nächsten kontrollierten Stop/Start weiter als laufend geschützt sein. Eine durch
hartes Prozessende verwaiste Operationssperre wird nicht automatisch aufgrund
ihres Alters entfernt. RCON-`save-on` wird bei Fehler versucht; bei ausgefallenem
RCON kann seine tatsächliche Ausführung nicht garantiert werden.

## Konfliktauflösung bei Fortsetzung

`plugin_browser.py` enthielt den HASEC-Konfliktblock mit aktuellem Projektstand
und altem Workerstand. Der aktuelle Projektstand wurde übernommen und nur
`world_action` mit Fix F zusammengeführt. Ein Textvergleich bestätigt: Außerhalb
dieses Handlers unverändert zum aktuellen Projektteil des Konflikts. Sämtliche
Konfliktmarker sind entfernt; die beiden Admin-Suiten bestehen.

## Fix F2

Die fünf Befunde der Zweitprüfung sind behoben. Keine neuen Bedienelemente,
keine Layoutänderung; `plugin_browser.py` behandelt Sperren-/Journalfehler über
den bestehenden Fehlerweg und sichert die Veröffentlichung von Aktivierungs-
aufträgen mit einer eigenen Reservierung sowie eindeutigen Queue-Dateinamen. W5/W7, Plugin-Weltdaten-Export und Papierkorb-Leeren
bleiben außerhalb des Umfangs.

### (1) Überschneidende Dimensionsnamen

**Ursache:** Der Löschschutz verglich Hauptwelt/ID, die Verschiebung umfasste
zusätzlich `_nether` und `_the_end`. Bereits registrierte Dimensionsnamen
konnten dadurch Weltteile einer geschützten Welt verschieben.

**Lösung:** `protected_worlds` ermittelt aktive Welt, Laufzeitwelt, Vormerkung
und eingereihte beziehungsweise zur Veröffentlichung reservierte Aktivierungsziele.
`delete_to_trash` vergleicht die vollständigen
Namensmengen aus Hauptwelt, Nether und End ohne Beachtung der Großschreibung.
Jede Überschneidung sperrt die gesamte Löschung, auch wenn die geschützte
Hauptwelt ein Dimensionsordner der zu löschenden Welt ist. `create_world`
verweigert neue kollidierende Registrierungen in beiden Richtungen.

**Tests:** `test_dimensions_protected_in_both_directions` (alle vier
ursprünglichen Schutzquellen plus Reservierungen, beide Dimensionen, beide Richtungen),
`test_registration_rejects_dimension_collisions_both_directions`.

### (2) Symlinks bei Normalstart, Autostart und Neustart

**Ursache:** `resolve` prüfte die aufgelöste Pfadgrenze, aber keine internen
Symlinks; der normale Start nutzte diesen schwächeren Pfad.

**Lösung:** `resolve` prüft alle drei Weltteile mit `world_parts`, wie die
ausdrückliche Aktivierung. Der Controller schützt auch den normalen Start mit
der Weltsperre. Die Shell prüft vor Auswahl und Laufzeitvorbereitung zusätzlich
Medien-Symlinks und offene Journale. Fehler werden bis zum Startaufruf
weitergegeben; `/start` wird dann nicht aufgerufen. Der interne Besitzhinweis
für die Weltsperre gilt nur für synchrone Aufrufe; Hintergrundschleifen
übernehmen ihn nicht.

**Tests:** `test_resolve_rejects_internal_and_external_symlinks_in_all_parts`,
`test_normal_autostart_and_restart_reject_symlinks_before_launch` (18 Varianten),
`test_background_loops_do_not_inherit_world_lock_ownership`,
`test_world_lock_released_when_configuration_exits_shell`. Der letzte Test
prüft auch `fail()`/Shell-Exit: Ein auf den sperrenden Prozess begrenzter
EXIT-Trap gibt die Weltsperre bei Konfigurationsfehlern frei.

### (4) Abbruch zwischen Verschiebeschritten

**Ursache:** Nur abgefangene Exceptions lösten eine Rücknahme aus. Nach
Prozessabbruch existierte kein vollständiger, wiederholbarer Verschiebeplan.

**Lösung:** Vor Tombstone und erstem Move wird
`RUNTIME_DATA_DIR/.ha-world-trash-journal.json` mit Quellen, Zielen und vorherigem
Tombstone-Zustand geschrieben: temporäre Datei, Flush/fsync, `os.replace`, auf
POSIX zusätzlich fsync des Journalverzeichnisses. Das Journal liegt außerhalb
des Medien-Backups. Jeder neue Sperrenbesitzer und der Start-/CLI-Pfad prüfen
es vor weiteren Weltoperationen.

Ein offenes Journal im Zustand `moving` wird deterministisch rückwärts
zurückgenommen. Jeder Schritt prüft Quelle und Ziel: vorhandene Quellen werden
niemals überschrieben, fehlende beziehungsweise doppelt vorhandene Weltteile
führen zu einem Fehler mit Journal- und Papierkorbpfad. Journal und Daten
bleiben erhalten; Aktivierung, Neuanlage und Import bleiben gesperrt. Eine
unterbrochene Rücknahme kann wiederholt werden. Nach vollständiger Rücknahme
wird ein neu angelegter Tombstone entfernt und die Registrierung bleibt bestehen.

Nach allen erfolgreichen Moves wird `complete` atomar geschrieben; erst dann
wird das Journal entfernt. Ein verbliebenes `complete`-Journal wird beim nächsten
Vorgang lediglich abgeschlossen: Die ganze Welt befindet sich bereits im
Papierkorb. Ein Abbruch vor dem anschließenden Optionsspeichern kann dann noch
eine als fehlend markierte Registrierung hinterlassen, aber keine zerrissenen
Weltteile und keine alte Vanilla-Kopie, die wieder importiert wird.

**Tests:** `test_process_death_after_every_move_recovers_before_next_action`
wirft nach jedem der sechs tatsächlichen Moves (drei Medien-, drei
Laufzeitordner) eine von `Exception` nicht erfasste `BaseException`.
`test_start_recovers_journal_under_lock`,
`test_failed_recovery_blocks_actions_and_preserves_both_copies`,
`test_stale_world_lock_blocks_recovery_until_explicit_release` ergänzen Start,
Konflikte und verwaiste Sperren. Die bisherigen normalen Rücknahmetests bleiben
grün.

### (3) Gemeinsame Koordination für Export und Backup

**Ursache:** Export und Backup hielten getrennte Sperren und konnten einander
mit unabhängigem `save-on` die Speicherpause vorzeitig beenden.

**Lösung:** Export nutzt zusätzlich dieselbe Verzeichnissperre
`BACKUP_DIR/.operation-lock` wie Backup und Restore (Standard:
`<Medienordner>/backups/.operation-lock`). Sie bleibt von vor dem ersten
RCON-Aufruf bis nach Archivierung, `save-on` und Veröffentlichung gehalten.
Der zweite Vorgang wird sofort mit Fehlermeldung abgewiesen, ohne RCON zu
senden. Python gibt die Sperre in `finally` frei, Backup behält seine bestehenden
Cleanup-Traps. Die Backup-Logmeldung nennt nun auch Export.

Diese Wiederverwendung ist einfacher als eine referenzgezählte Pause und
benötigt keinen neuen persistenten Zähler. Sperrreihenfolge: **Welt → Backup**;
Backup fordert niemals die Weltsperre an. Daher kann der Weltwechsel mit
gehaltener Weltsperre weiterhin `create_backup "world-switch" "true"` aufrufen.
W4 bleibt unverändert: unabhängig vom Shutdown-Schalter, ohne Cooldown,
Backupfehler verhindert die Aktivierung.

**Tests:** `test_export_holds_backup_lock_through_read_and_save_on`,
`test_backup_holds_export_lock_through_read_and_save_on` verwenden Event-/stdin-
Barrieren während des echten Archivlesens, Bash-Backup und RCON-Protokoll.
`test_stale_backup_lock_is_not_broken_and_export_errors_release_it` prüft
Fehlerfreigabe und verwaiste Sperren. Bestehende W4- und Fix-B-Tests bleiben grün.

### (5) Vorgemerkte und eingereihte Wechselziele

**Ursache:** Nach Schreiben der Vormerkung wurde die Weltsperre vor dem Einreihen
freigegeben. Eine zweite Anfrage konnte diese einzelne Vormerkung ersetzen,
bevor der erste Queue-Eintrag existierte. Außerdem entfernte der Controller
Queue-Dateien bereits vor der Übernahme des Auftrags. Dateinamen aus
Millisekunde/PID konnten zwei Aufträge derselben Millisekunde überschreiben.

**Lösung:** Der Löschschutz liest Vormerkung, alle eingereihten
`world.activate`-/`world_slot`-Ziele und eigene Reservierungen einschließlich
ihrer Dimensionen. Beide Aktivierungszweige des Welten-POST und die älteren
Steuerungswege (`start` mit Ziel, `world`, `world_slot`) schreiben unter
der Weltsperre eine eigene `RUNTIME_DATA_DIR/.ha-world-activation-*.json` mit
dem Ziel. Erst danach geben sie die Weltsperre frei und veröffentlichen den
Queue-Auftrag. Die Reservierung bleibt bis nach der Veröffentlichung erhalten
und wird im `finally` entfernt; bei einem normalen Einreihungsfehler wird sie
ebenfalls freigegeben. Mehrere konkurrierende Anfragen überschreiben sich nicht.
Der Löschschutz liest Reservierungen vor der Queue, sodass während dieser
Übergabe mindestens eine der beiden Quellen das Ziel schützt.

Der Controller entfernt den Queue-Eintrag erst nach der Bearbeitung. Queue-
Dateinamen enthalten zusätzlich ein Zufallssuffix; das abschließende `replace`
veröffentlicht weiterhin nur vollständige JSON-Dateien. Die Weltsperre wird
weiterhin vor `enqueue_command` freigegeben, damit der Controller übernehmen
kann. Keine Änderung an W4.

**Tests:** `test_pending_target_is_protected_during_enqueue_gap`,
`test_competing_activation_keeps_first_target_protected_until_queued`
(normale und Sofort-Aktivierung sowie die drei älteren Steuerungsvarianten;
zweite Anfrage ersetzt Vormerkung vor erster Veröffentlichung), `test_activation_queue_does_not_overwrite_same_millisecond_requests`,
`test_failed_enqueue_releases_reservation_and_world_lock`,
`test_abandoned_activation_reservation_is_not_broken`,
`test_controller_keeps_queued_target_until_switch_has_lock` sowie die
Dimensionsmatrix aus (1), jetzt auch mit reservierten Zielen.

### Prüfung und Restgrenzen von F2

Gezielte Suiten: Fix F2, Fix F, Fix B, Fix C und world_manager; außerdem
Python-Syntax und einzeln `bash -n` für Controller, common.sh und backup.sh.
Wörtliche Ausgaben und Exitcodes stehen in
`docs/arbeitsstand/ord-hassos-fix-f2.md`. `tests/run.sh` entdeckt die neue Datei
automatisch. Den vollständigen Prüflauf führt HASEC aus.

Keine Installation und keine Wurzel-.gitignore nötig; Fixtures bleiben in
`.hasec-tmp/`. Shellskripte behalten LF. Die echte Symlink-Erzeugung der alten
Fix-F-Suite wird auf diesem Windows-Host mangels Rechten übersprungen; die neuen
OS-Mock-/CLI-Tests laufen vollständig. Linux-, Stromausfall- und echter
Minecraft-/Home-Assistant-Betrieb sind nicht geprüft.

Verwaiste Welt- und Backup-Sperren sowie Aktivierungsreservierungen werden
absichtlich nicht nach Alter gebrochen. Bei Prozessabbruch zwischen Reservierung
und Queue-Veröffentlichung bleibt die betroffene Welt gegen Löschen geschützt;
eine verwaiste Reservierung muss nach Prüfung ausdrücklich freigegeben werden.
Unlesbare/unvollständige Reservierungen sperren das Löschen mit Dateipfad in der
Fehlermeldung. Eine persistente Reservierung ist bewusst kein automatisch erneut
ausgeführter Aktivierungsauftrag.
Nach SIGKILL muss deren Besitzerzustand geprüft und eine tatsächlich verwaiste
Sperre ausdrücklich freigegeben werden; erst danach erfolgt die automatische
Journal-Rücknahme unter einer neu erworbenen Weltsperre. Ein unterbrochener
dateisystemübergreifender Move kann beide Kopien hinterlassen: Dann wird sicher
abgebrochen und der Papierkorbpfad gemeldet, statt eine Kopie zu löschen.
Bei nicht erreichbarem RCON kann weiterhin nur der Versuch von `save-on`
garantiert werden.

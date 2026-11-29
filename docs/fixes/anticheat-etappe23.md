# Anticheat Etappe 2/3

## Etappe 2 – Ergebnis

Backend umgesetzt und in Lauf 4 nachgebessert; aktuell 145 gezielte Tests in fünf betroffenen Suiten grün. Lauf 3 belegte zusätzlich den Integrationsstand mit 207 Tests in zehn Suiten (170 Anticheat-/Admin-/Options-Tests plus 37 Challenge-Integrationstests). Kein Commit, keine Web-Recherche, keine neue Profilwahl oder andere Bedienoberfläche. **Linux/Live ungetestet.** Etappe 3 ist nicht umgesetzt.

### Geänderte Dateien

Unter `minecraft-java/rootfs/usr/local/lib/ha-minecraft/`:
- `plugin_service.py` neu: gemeinsame Plugin-Warteschlange, Identität, SHA-512, Herkunft, Nutzerabsicht und Transaktionen.
- `security.py`: wirksame Profile, Security-Anbindung, Anti-Xray-Rücknahme/Status, Ereignisauswertung, Vanilla-Laufzeitdaten und Härtungsfunktionen.
- `plugin_browser.py`: Upload/Deaktivierung/Löschen an den Dienst übergeben, explizite Grim-Installations-/Update-/Enable-Anfragen weitergeben.
- `bedrock.py`: auch Geyser/Floodgate verwenden den Dienst, einschließlich Wiederherstellung und Deaktivierung.
- `options_config.py`: Profildefault/Validierung/Supervisor-Übernahme, Kick-Paketdefault false.
- `common.sh`: Vanilla-Härtung vor Start, Laufzeitwurzel an Unterprozesse exportieren.

Außerdem: `minecraft-java/config.yaml`, `minecraft-java/rootfs/usr/local/bin/ha-minecraft`, `tests/test_security_etappe23.py` neu, vier bewusst angepasste Altsuiten (`test_security.py`, `test_security_fix_e.py`, `test_security_etappe1.py`, `test_bedrock.py`), Einbindungskommentar in `tests/run.sh`, dieser Bericht und `docs/arbeitsstand/ord-hassos-anticheat-etappe2.md`. Bestehende Dateizeilenenden wurden beim Bearbeiten beibehalten; tools/*.cmd und tmp_vr1o119 nicht angefasst.

### Profilregeln

`anticheat_profile: off|balanced|strict`, Default `balanced`. Die reine Funktion `effective_anticheat_config` kopiert ihre Eingabe und liefert die Wirkung; gespeicherte Nutzerwerte werden nicht umgeschrieben. Ungültige Profile werden abgewiesen. Die neue Option steht im Addon-Schema, fehlt absichtlich in den expliziten Admin-Feldlisten: **wartet auf Mockup**.

| Regel | off | balanced | strict |
|---|---|---|---|
| Security-Eingriff | aus, eigene Änderungen zurücknehmen | aktiv, einzeln abschaltbar | aktiv, einzeln abschaltbar |
| Automatische Beta/Versionswechsel | aus | aus | aus |
| Addon-Kicks | aus | aus | explizite Altoption darf anfragen, Kontextgrenze sperrt bis Etappe 3 |
| Private Grim-Template-Alerts | keine Neuinstallation | 5 VL / alle 5 | 3 VL / alle 3 |
| Template remove-violations-after | – | 300 s | 300 s |
| Lernphase als Policyvorgabe | 7 Tage | 7 Tage | 7 Tage |

Einzeloptionen dürfen Schutz abschalten oder verschärfen: niedrigere Alertschwellen/-intervalle werden übernommen; Engine 1 fällt auf 2, Engine 3 bleibt möglich. Beta, automatische Updates, öffentliche Grim-/Addon-Meldungen und Balanced-Kicks bleiben unabhängig von alten True-Werten aus. Bestehende private RCON-Ziele ops/named_players bleiben möglich; öffentliche Ziele werden gesperrt. Xray bleibt Diagnose und wird nie sanktioniert. `grim_kick_enabled` ist in beiden Paketdefaultquellen false; ein gespeichertes True bleibt gespeichert, wird jedoch durch das Profil und die Kontextgrenze begrenzt.

`sanction_context_ready` ist der gemeinsame geschlossene Erweiterungspunkt in `evaluate_grim_sanction`. Vorgaben für Etappe 3 werden als Daten mitgegeben: 30-s-Fenster, mindestens 3 Fenster in 300 s, mindestens 2 Checkfamilien, höchstens 10 s Ereignisalter, 300 s Cooldown, 30 s Join-/Respawn-/Weltwechsel-Schonzeit, bestätigter Java-Client. **Noch keine neue Live-Kontextprüfung und kein Lernphasentimer.** Bis zu deren Implementierung gibt es auch bei strict keine Addon-Kicks. Keine Auto-Bans.

### Plugin-Dienst und kontrollierter Start

Identität kommt aus `paper-plugin.yml` beziehungsweise `plugin.yml`, nicht aus dem JAR-Dateinamen. Umbenannte Grim-JARs werden erkannt; bei einer expliziten Ersetzung werden alle aktiven JARs derselben Identität gesichert und durch genau eine ersetzt. Benutzeruploads werden auf Descriptor/ZIP geprüft und beim Empfang mit SHA-512 versehen. Das belegt Transport-/Speicherintegrität, **keine Herausgeberauthentizität**.

Remote-Dateien benötigen einen gelieferten SHA-512. Modrinth liefert ausschließlich stabile Treffer für eine konkrete Minecraft-Version und einen passenden Bukkit/Spigot/Paper-Loader. Kein ungefilterter Fallback; unbekanntes LATEST reicht nicht zur Kompatibilitätsfreigabe. Direkte URLs einschließlich einer externen PLUGINS-Variable benötigen `https://…#sha512=<128 Hexzeichen>`; ohne Hash wird die Quelle abgewiesen. Die an `/start` weitergereichte Variable PLUGINS ist leer, damit kein zweiter Downloadweg entsteht. Presets werden ebenfalls über die kompatible Modrinth-Auflösung geführt.

Alle Plugin-Aktionen gehen zunächst nach `<Datenwurzel>/plugin-service/pending.json`; die Bytes liegen dort außerhalb des Plugin-Ladeverzeichnisses. Eine über Thread-/Prozesssperre serialisierte Aktivierung erfolgt nur aus dem kontrollierten Startpfad vor `/start`. SHA-512 und Identität werden dabei erneut geprüft. Vor Änderungen sichert der Dienst aktive JARs und das zugehörige Config-Verzeichnis. Ein Journal ermöglicht Rücknahme nach Schreibfehler oder beim nächsten Aufruf nach Prozessabbruch, einschließlich Registry und Warteschlange. Die Sicherungen bleiben unter `plugin-service/rollback/`; es gibt in dieser Etappe keine neue Rollback-Bedienoberfläche und keine automatische Rücknahme erst später erkannter Minecraft-Laufzeitfehler. Kein fsync-/Stromausfallnachweis.

Manuell deaktivierte Plugins bleiben als `user_disabled` vermerkt. Security, Startquellen und Bedrock dürfen sie nicht selbst wiederherstellen. Auch alte JARs in plugins-disabled ohne Herkunftsregister gelten konservativ als Nutzerdeaktivierung. Wiederaktivieren erfordert die explizite bestehende Enable-Aktion oder einen bewussten Upload. Alte eigene `.jar.disabled` sowie vom Dienst selbst wegen einer ausgeschalteten Funktion abgelegte JARs können beim erneuten Einschalten wiederhergestellt werden. Bei mehreren archivierten Versionen muss der gespeicherte Hash passen. Eine erneute automatische Quelle überschreibt keine bereits wartende explizite Installation.

**Grim-Pin offen:** Im übergebenen Bestand ist kein konkret geprüfter Build samt Hash und Zielversionen belegt. `VERIFIED_GRIM_BUILD = None`; eine automatische Erstinstallation wird deshalb mit klarer Backend-Meldung abgewiesen. Vorhandene JARs werden nicht automatisch ersetzt. Eine bewusste Installations-/Update-Anfrage darf einen kompatiblen Stable samt Kataloghash vormerken. Der Erweiterungspunkt für einen später geprüften Pin verlangt Version, SHA-512 und erlaubte Minecraft-Versionen. Eine Kompatibilitätsangabe im Katalog ist kein eigener Live-Test.

Grim-Punishments werden nur bei fehlender Datei und vorhandener `punishments.yml`-Ressource der tatsächlich bezogenen JAR initialisiert. Daraus bleiben Checks und native Setback-Kommandos erhalten; hinzu kommen private Profilalerts und 300 s Abbauzeit. Andere Template-Aktionen, insbesondere Kick/Ban/öffentliche Meldungen, werden nicht übernommen. **Vorhandene punishments.yml wird niemals durch Profil-/Installationsautomatik überschrieben.** Fehlt die Ressource, wird keine vermeintliche Build-Vorlage erfunden; Grim muss seine Datei selbst erzeugen. Manuelle Nutzerregeln können deshalb von den Profilvorgaben abweichen; der Status unterscheidet diese von Addon-Kicks.

Die bestehenden Browser-Seiten, Felder und Beschriftungen bleiben bestehen. Nur Aktionsstatusmeldungen für Upload/Deaktivierung/Löschen melden nun korrekt die Vormerkung zum nächsten Start. Die vorhandene Anzeige „Automatischer Kick“ berücksichtigt eine positiv bestätigte Grim-Laufzeit für erkannte eigene Plugin-Kickkommandos; Addon-Kicks bleiben separat als gesperrt gemeldet. Keine Profilwahl, Cheat-Protect-Karte oder MQTT-/Bedien-UI ergänzt.

### Status und Anti-Xray

Anti-Xray prüft tatsächliche Werte statt Dateiexistenz. Defaults werden mit Overworld-/Nether-/End-Overrides zusammengeführt; sowohl verschachtelte Dimensionen als auch getrennte Weltordner werden berücksichtigt. Die Gesamtbestätigung verlangt wirksamen Schutz in allen angeforderten Dimensionen. End erhält standardmäßig ein ausgeschaltetes Override, damit es nicht versehentlich die globalen Defaults erbt. Engine 2, update-radius 2; vorhandene Build-Blocklisten bleiben erhalten. Fehlende Blocklisten führen zu einer unbestätigten Schutzwirkung mit Warnung, nicht zu erfundenen versionsunabhängigen Listen. Laufzeitaktivität bleibt ausdrücklich unbekannt; Diskkonfiguration allein ist kein Live-Nachweis.

`anti-xray-managed.json` hält vorherige und zuletzt gesetzte Werte. Beim Abschalten werden nur noch unverändert vom Addon verantwortete Schlüssel zurückgenommen; spätere Nutzeränderungen bleiben erhalten. Für den übernommenen Etappe-1-Stand wird dessen gespeicherte Liste verwalteter Dateien berücksichtigt. Neustartbedarf bleibt über Statuspolls erhalten und wird erst im kontrollierten Startpfad quittiert.

`grim_event_log_enabled=false` unterdrückt neue Einträge in der Ereignisanzeige, nicht Cursor, Auswertung oder Kombinationsverarbeitung. Alte Anzeigedaten bleiben erhalten. Der normale read-only Statuspfad installiert auch ohne vorhandenen Security-Zustand keine Plugins.

### Vanilla und Verbindungshärtung

Vanilla-Statistik, UUID-Zuordnung und zugehöriger Status lesen die Laufzeitwurzel `RUNTIME_DATA_DIR` (Default `/data`); Security-Zustandsdateien bleiben am bisherigen Ort. Vor dem Vanilla-Start werden ausschließlich fehlende Werte in der vom Addon verwalteten server.properties ergänzt: online-mode true, Java-only enforce-secure-profile true, prevent-proxy-connections false, network-compression-threshold 256, max-tick-time 60000, enable-command-block false und rate-limit 0. Vorhandene Werte haben Vorrang, einschließlich bewusst deaktiviertem Online-Modus; die entsprechenden Startvariablen erhalten dieselben Werte. Explizite Addon-Optionen für online_mode/enable_command_block gelten bei fehlendem Dateiwert. Allow-flight wird durch die Härtungsfunktion nicht verändert. Speichersymlinks bleiben erhalten.

Bukkit connection-throttle wird nur bei fehlendem Wert und direktem Betrieb auf 4000 gesetzt. Bestehende Werte einschließlich -1 bleiben erhalten. Bei konfiguriertem Bedrock, per Descriptor erkanntem Geyser sowie erkanntem BungeeCord/Velocity bleibt der Wert zur eigenen Abstimmung offen. Kein IP-Ban.

### Tests und bewusste Alttest-Anpassungen

Neue Datei `tests/test_security_etappe23.py`, Abschnitt Etappe 2: **46 Tests** für Profile/Validierung/unsichtbares Admin-Feld, Kontextgrenze, Hash/Identität, Vormerkung, manuelle/legacy Deaktivierung, Dateiaustausch, Config-Erhalt, Fehler-Rollback, Abbruch-Wiederanlauf, Parallelität, Modrinth, Grim-Installationsentscheidung, Anti-Xray, Ereignisanzeige, Vanilla, Throttle, tatsächliche Punishment-Aktionen und die echte Shell-Übergabe von PLUGINS. Der vorhandene test_*.py-Glob in run.sh bindet die Datei automatisch in einem separaten Prozess mit leerem stdin ein; Kommentar ergänzt, FIX_B_BASH/HA_TEST_BASH beibehalten.

Bewusst geänderte Alttests:
- Etappe 1: Installationsfixtures fordern nun explizite Installation plus kontrollierten Start an, damit die echten Hash-/Kompatibilitätsprüfungen weiterhin erreicht werden. Die bisher erlaubte automatische kompatible Beta wird nun abgewiesen. Kontext-/Cooldown-Tests verwenden strict und simulieren nur `sanction_context_ready=True`, um ihre bisherigen Assertions vollständig zu erhalten. Die neue Suite prüft die reale geschlossene Grenze.
- Fix E: dieselbe isolierte Kontextsimulation auch in Thread-/Spawn-/Mehrmodulprüfungen. Echte deterministische Descriptor-JARs ersetzen Byteattrappen. A5 prüft Dienstwiederherstellung beim Start und explizite legacy Wiederherstellung; A6 expliziten validierten JAR-Wechsel beziehungsweise Downloadfehler; A7 verweigert automatische Beta. Sonstige Assertions erhalten.
- Security: Anti-Xray-Listenfixture enthält nun auch eine echte Ersatzblockliste. Ausschalten prüft den Dienstarchivpfad beim kontrollierten Start. Paket-Kickdefault erwartet grim_kick_disabled; der isolierte bestehende Cooldowntest simuliert die künftige Kontextfreigabe. Admin-Upload-/Lösch-/Deaktivierungstests prüfen Warteschlange, unveränderte aktive Bytes vor Start und Wirkung nach Start; Berechtigungsgegenproben bleiben erhalten.
- Bedrock: echte Descriptor-JARs und kontrollierter Start statt Dateinamen-/Textattrappen und sofortiger Verschiebung.

Prüfbefehle: `python .hasec-tmp/run_retained.py tests/<Suite>.py`, mit PYTHONDONTWRITEBYTECODE=1 und TEMP/TMP unter `.hasec-tmp`. Der lokale Runner bewahrt ausschließlich TemporaryDirectory-Testreste; Assertions bleiben erhalten. Der neue Shell-Test verwendet HA_TEST_BASH/FIX_B_BASH oder explizit Git-Bash, nicht den WSL-Alias.

Prüfstand Lauf 3 (aktuelle Lauf-4-Prüfungen siehe unten):

| Suite | Ergebnis |
|---|---:|
| test_security_etappe23.py | 44/44 |
| test_security_etappe1.py | 25/25 |
| test_security_fix_e.py | 23/23 |
| test_security.py | 44/44 |
| test_bedrock.py | 7/7 |
| test_options_consistency.py | 4/4 |
| test_admin_grouped.py | 12/12 |
| test_admin_save_atomic.py | 11/11 |
| test_challenge_handler.py | 15/15 |
| test_challenge_followups.py | 22/22 |

Zusätzlich Python-Syntax, `bash -n` für Controller/common.sh/run.sh und `python tests/validate_config.py` grün. **Volltest übernimmt HASEC; hier nicht gestartet.** Keine neuen Abhängigkeiten installiert.

### Fortsetzung Lauf 2 – Integration und Nachbesserungen

Die übergebene Kopie enthielt Voll-Datei-Konfliktmarker in Controller, Plugin-Browser und tests/run.sh. Diese wurden zusammengeführt: Anticheat-Startpfade und Plugin-Dienst bleiben erhalten, ebenso die neuere Challenge-tick-Anbindung, Challenge-API, Statusvalidierung und korrekte Handler-Einrückung. Die beiden Challenge-Suiten bestätigen die erhaltene Integration; zusätzlich wurden die Challenge-Bereiche direkt mit der Projektseite des Konflikts verglichen. Keine UI-Struktur oder Beschriftung neu geändert.

Vier zusätzliche Tests in test_security_etappe23.py sichern die Nachbesserung:
- Status ohne gespeicherten Prepare-Zustand beachtet grim_enabled/Servertyp und meldet Neustartbedarf ausschließlich aus tatsächlichen vorgemerkten Änderungen. Zuvor rot: grim_enabled=false wurde ignoriert und Neustartbedarf pauschal behauptet.
- Status nach Plugin-Aktivierung liest installierte Version und Vorhandensein aus den aktiven Descriptors, Nutzerdeaktivierung und Vormerkung aus dem Plugin-Dienst. Updatebedarf wird gegen die aktuelle Version neu berechnet. Zuvor rot: alte Version und bereits erledigte Update-Meldung blieben gespeichert. Manuelles Deaktivieren wird vor/nach dem kontrollierten Start geprüft; Status löst keine Installation aus.
- Abschalten erfasst auch die dokumentierten Etappe-1-Dateien einer früher aktiven Welt. Zuvor rot: ein Weltwechsel ließ diese Dateien außerhalb der neuen Zielliste aktiv zurück.
- Die Rücknahme verwalteter Dateien lehnt aufgelöste Pfade außerhalb der Datenwurzel ab. Die Gegenprobe verwendet ausschließlich Unterverzeichnisse der Testwurzel und bestätigt unveränderte fremde Bytes.

Keine Alttest-Anpassung in Lauf 2. Die drei funktionalen Regressionstests wurden zunächst rot nachgestellt; die vier neuen Tests und alle oben aufgeführten Suiten sind abschließend grün. Python-Syntax im Speicher geprüft (keine Bytecode-Ausgabe), Bash-Syntax und config.yaml-Smokecheck ebenfalls grün. Keine komplette tests/run.sh-Ausführung. Die zwei unbeschriebenen Prüfbefunde aus der Sitzungsübergabe konnten mangels Wortlaut nicht zugeordnet werden; die hier behobenen Probleme sind eigenständig am Code belegt. Board-/Architect-Werkzeuge waren nicht verfügbar.

### Fortsetzung Lauf 3 – Nutzerabsicht bei Journal-Rücknahme

Keine Konfliktmarker im übernommenen Code. Die zehn gezielten Suiten wurden am tatsächlichen Stand erneut ausgeführt, nicht nur aus dem Vorgängerbericht übernommen.

Zwei zusätzliche Regressionstests belegten einen Wiederanlauffehler: Bricht die JAR-Aktivierung ab und folgt vor dem nächsten Start eine Nutzerdeaktivierung oder ein neuer Upload, ersetzte die Journal-Rücknahme die aktuelle Warteschlange durch den älteren Stand. Grim wurde damit trotz neuer Deaktivierung wieder installiert; neue Versionen und zusätzliche Plugins gingen verloren.

`plugin_service._restore_snapshot` ergänzt jetzt die vor der Transaktion vorhandenen Aufträge um die aktuelle Warteschlange, deren Einträge Vorrang haben. So bleiben sowohl verbrauchte, wiederholbare Aufträge als auch neuere Nutzerentscheidungen erhalten. Die Rücknahme und JAR-Aktivierung finden weiterhin ausschließlich beim kontrollierten Start unter der Dienstsperre statt; ein Upload löst keine unmittelbare Reparatur aktiver Dateien aus.

Neue Tests `test_recovery_preserves_user_disable_after_interrupted_update` und `test_recovery_preserves_uploads_after_interrupted_update`: beide vor der Änderung rot, danach grün. Keine Alttests geändert. Endstand der obigen zehn Suiten: **207/207 grün**, davon **44/44 Etappe 2**; Python-/Bash-Syntax, config.yaml-Smokecheck und Konfliktmarkerprüfung ebenfalls grün. Kein Volltest, keine Installation, Recherche, Bereinigung oder Git-Schreibaktion. LF der geänderten Python-Dateien erhalten. Geändert in diesem Lauf: plugin_service.py, test_security_etappe23.py und die beiden beauftragten Dokumente. Der temporäre Prüfrunner und Testreste liegen ausschließlich unter .hasec-tmp.

### Fortsetzung Lauf 4 – Punishment-Status

Die Eingangskontrolle bestätigte den übernommenen Stand ohne Konfliktmarker mit 143 bestandenen Tests in den fünf Security-/Bedrock-Suiten. Eine zusätzliche Gegenprobe zeigte: Die Rohtextsuche meldete Kommentare, Meldungsargumente und Einträge ohne Grim-Zeitplan als automatische Kick- beziehungsweise Ban-Aktionen. Das war auch bei positiv bestätigter Grim-Laufzeit keine ausführbare Aktion.

`punishments_status` verwendet jetzt ausschließlich die geparsten `commands` eines gültigen Dokuments und deren erkanntes `VL:Intervall Aktion`-Format. Kick/Ban müssen die direkte Aktion mit `%player%` sein; `minecraft:kick`/`minecraft:ban` werden ebenfalls erkannt. Öffentliche tellraw-Erkennung folgt derselben direkten Befehlsprüfung. Kommentare und Argumenttexte zählen nicht. Unbekannte Befehlssyntax bleibt unbestätigt. Die bestehende Kickanzeige verlangt weiterhin eine positiv bestätigte Laufzeit; Addon-Kicks bleiben an der Etappe-3-Grenze gesperrt. Nutzerdateien, Layout und Beschriftungen bleiben erhalten; es werden keine neuen Sanktionen ausgeführt.

Zwei neue Regressionstests waren zunächst rot und sind nach der Korrektur grün. Sie prüfen auch Namenräume, öffentliche Meldungen, ungültige Dokumente und unveränderte Nutzerbytes. Keine Alttests geändert. **145/145 Tests grün:** Etappe 2 46, Etappe 1 25, Fix E 23, Security 44, Bedrock 7. Befehle: `python .hasec-tmp/run_retained.py tests/<Suite>.py`. Python-Syntax (15 Bibliotheks-/Testdateien), `bash -n` für Controller/common.sh/run.sh und `python tests/validate_config.py` grün; LF der bearbeiteten Python-Dateien erhalten. Kein Volltest, keine Installation, Recherche, Bereinigung oder Git-Schreibaktion. Änderungen dieses Laufs: security.py, test_security_etappe23.py und die beiden beauftragten Dokumente. Testreste und der neu erstellte Prüfrunner bleiben ausschließlich unter .hasec-tmp.

### Offene Annahmen und Grenzen

**Ungeprüfter Versionsnachtrag aus HASEC-Nachricht #1 (Architect):** Die Leitung berichtet aus ihrer Websuche bei Modrinth, Hangar und GitHub GrimAnticheat/Grim über angegebenen Minecraft-Support von 1.8 bis 26.3, Plattformen Spigot, Paper und Forks, Folia sowie Fabric; der 2.0-Zweig werde als feature-complete bezeichnet. Geyser-/Bedrock-Spieler seien laut Projekt vollständig von Grim ausgenommen. Dieser Worker hat die Quellen nicht eingesehen oder verifiziert; konkrete Fundstellen wurden nicht mitgeliefert. Alle Aussagen bleiben **ungeprüft und offen**. Daraus folgt weder eine harte Versionsbindung noch die Freigabe eines Builds, Hashes oder Loaders. Die bestehende Grenze bleibt: Bedrock-Spieler dürfen niemals anhand von Grim-VL sanktioniert werden; die verlässliche Clientbestätigung gehört zu Etappe 3.

Ohne Web-Recherche ausdrücklich **offen**: geprüfter Grim-Build/Hash/Zielversionen, tatsächliche Punishments-Ressource und Befehlssemantik jeder Grim-Version, konkrete Paper-Blocklisten/-Layout je Build sowie Geyser-/Floodgate-Verfügbarkeit im gefilterten Modrinth-Katalog. Die von `/start` ausgewerteten Property-Umgebungsvariablen sind nicht am realen Container verifiziert. Fehlende passende Version/Hash wird abgewiesen; es gibt keinen ungeprüften Ersatzdownload. Frische Installation mit LATEST kann deshalb bis zur konkreten Versions-/Buildfreigabe unvollständig bleiben.

Linux-Dateisperren, Home Assistant, echte Netzwerkdownloads, Paper/Purpur/Vanilla, RCON und Neustartabläufe sind **live ungetestet**. Die vollständige Etappe-3-Kontextprüfung samt Lernphasenzeitführung fehlt bewusst.

Testlaufproblem: Die alte Browser-Testumgebung leitete anfangs nur FOLDERS um. Der neue Dienst nutzte deshalb bei zwei lokalen Läufen versehentlich den Standardpfad `C:/media/minecraft-java/plugin-service` für Test-Metadaten. Fixture danach um DATA_DIR ergänzt; alle folgenden Tests bleiben unter `.hasec-tmp`. Außerhalb der Arbeitskopie wurde keine Bereinigung vorgenommen. Das ist ein Fehler dieses Laufs; die Testreste sind kein benötigter Bestandteil der Änderung.

## Etappe 3

Eigener Folgeauftrag: bestätigte Client-/Bypass-/Lag-/Schonzeit-/Weltwechsel-/Backup-Kontexte, Fenster- und Familiennachweis, Ereignisfrische, Lernphase und daran gebundene Freigabe des gemeinsamen Sanktionspfads. UI erst nach Mockup-Freigabe.

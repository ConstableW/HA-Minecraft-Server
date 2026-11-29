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

### Grim startet nicht: Server-Version zu neu

`parse_grim_runtime_status()` erkennt, wenn Grim wegen eines zu alten eingebetteten PacketEvents/cloud nicht startet (Live-Log Purpur 26.3, Grim 2.3.74: `Failed to start PacketManager` bzw. `Failed to register commands` zusammen mit `NMS_ITEM_STACK_CLASS is null` oder `Couldn't find asBukkitCopy or asCraftMirror method on CraftItemStack`). Neuer Zustand: `runtime_detection: server_too_new`, `runtime_reason: server_version_too_new`, `runtime_error: "Server-Version zu neu für diese Grim-Version"`; `healthy` und `runtime_compatible` sind `False`, also gilt Grim überall als nicht laufend. Das Sanktions-Gate liefert bei `healthy is False` den Code `grim_not_running`: keine Kicks, solange Grim nicht läuft (unbekannter Status `None` bleibt wie bisher). Die Marker zählen nur zusammen mit einer vertrauenswürdigen kritischen Grim-Zeile.

Minecraft 26.3 gilt als **nicht kompatibel/ungetestet**: Eine Modrinth-Angabe (`game_versions` mit 26.3) ist keine Prüfung; es gibt keinen Pin, `VERIFIED_GRIM_BUILD` bleibt `None`. Bei `minecraft_version=LATEST` wird die Serverversion nur aus dem Log gelesen und Kompatibilität nur gemeldet, nie angenommen. Linux/Live ungetestet.

### Grim-2.3.74-Vorlage

`grim_initial_config()` liest die Vorlage aus `punishments.yml` (alte Builds), sonst aus `punishments/en.yml` (Grim 2.3.74); fehlen beide, kommt `{}` zurück. Übernommen werden nur `[setback]` und `[log]`. Die Ereignisauswertung parst Konsolenzeilen „X failed Check (xN)“, die der Befehl `[alert]` erzeugt. Deshalb ersetzt die addon-eigene private `[alert]`-Zeile (Schwelle/Intervall aus `effective_anticheat_config`) den Alert der Vorlage. Kick, Ban, Konsolenbefehle, `[webhook]` und `[proxy]` werden nie übernommen; eine vorhandene Nutzer-`punishments.yml` wird nie ersetzt. Der Laufzeit-Dateiname in 2.3.74 ist unbelegt; Linux/Live ungetestet.

### Ergebnis

Nur Backend. `sanction_context_ready(paths, options, player)` in `security.py` ist kein geschlossener Platzhalter mehr. Die Funktion berechnet die Freigabe jetzt aus persistierten Kontextdaten und liefert ein `SanctionContextDecision` zurück. Das ist ein dict mit `ready`, `reason`, `player` und `evaluated_epoch`; es ist nur dann wahr, wenn alle Kontexte **positiv bestätigt** sind. Fehlt ein Signal oder ist es unklar, gibt es keine Sanktion (fail closed). Der gemeinsame Pfad `evaluate_grim_sanction` (VL-Schwelle und Kombinationen) meldet eine Sperre als `reason: context_not_confirmed` plus `context_reason: <Code>`. Den Code schreibt er auch ins Autokick-Ereignis (`details.context_reason`).

Es gibt nach wie vor keine Bans, keine öffentlichen Meldungen und keine neue UI; Xray bleibt reine Diagnose (`xray_not_sanctionable`). Addon-Kicks gibt es nur bei Profil `strict` **und** `grim_kick_enabled` (Default false). Balanced und off kicken nie. Der Cooldown beträgt mindestens 300 s; kleinere Regel- oder Default-Werte werden angehoben. `VERIFIED_GRIM_BUILD` bleibt None. Weder `plugin_browser.py` noch `config.yaml` noch `plugin_service.py` wurden geändert. **Linux/Live ungetestet.**

Die Konstanten aus Etappe 2 liegen jetzt als `GRIM_CONTEXT_POLICY` vor, und `effective_anticheat_config` liefert davon eine Kopie aus. Ergänzende Grenzwerte stehen in `SANCTION_CONTEXT_LIMITS`: Bridge-Kontext höchstens 60 s alt, TPS-/MSPT-Probe höchstens 60 s alt, TPS ≥ 19, MSPT ≤ 50, Ping ≤ 300 ms, 300 s Ruhe nach „Can't keep up!“ und 5 s Uhrtoleranz. Die Doku nennt keine Obergrenze je Fenster. Deshalb gibt es keine solche Sanktionsregel, nur eine Speicherbegrenzung von 200 Ereignissen je Spieler.

### Datenquellen

Neuer Speicher `security/sanction-context.json`. Er wird im bestehenden Cursor-Lauf von `collect_grim_log_events` gefüllt, nur aus `latest.log`, mit der **Logzeit** der Zeile (HH:MM:SS in Container-Ortszeit) statt der Verarbeitungszeit:
- `[User Authenticator #n/INFO]: UUID of player X is <uuid>`: startet eine neue Sitzung, ältere Belege des Spielers werden verworfen.
- `X joined the game` (Join-Schonzeit) und `X left the game` (Sitzung gelöscht), jeweils nur in der vertrauenswürdigen Serverhülle.
- `Can't keep up!` → Server-Lag.
- Geyser-/Floodgate-Zuordnungszeilen (Muster wie `player_model.py`) → Bedrock-Marker, 7 Tage gültig. Sie werden in jeder Zeile gesucht, weil eine Fälschung nur Kicks verhindert.
- `[HAMinecraftBridge] {json}` (Hülle wie Etappe 1 H1), **neue Schnittstelle**: `player_context` {player, uuid, platform, floodgate, geyser, exempt, op, ping_ms}, `player_respawn`, `player_world_change`, `player_join` sowie `server_performance` {tps, mspt}.
- Grim-Verstöße: Check, Familie und Logzeit. Verstöße ohne Logzeit zählen nie.
- Außerdem werden direkt gelesen: `ops.json`, `server.properties` (online-mode), `plugins/floodgate/config.yml` (username-prefix), `RUNTIME_DATA_DIR/.ha-world-operation-lock`, `.ha-world-trash-journal.json`, `.ha-world-activation-*.json`, `MINECRAFT_PENDING_SLOT_FILE`, `world.activate`/`world_slot` in `MINECRAFT_COMMAND_DIR`, `BACKUP_DIR/.operation-lock` (Default `<Datenwurzel>/backups`) und `MINECRAFT_CONTROL_STATE_FILE`.

### Sperrbedingungen (Prüfreihenfolge, erster Treffer gewinnt)

| reason | Bedingung |
|---|---|
| `profile_invalid` / `profile_not_strict` | ungültiges Profil bzw. nicht strict |
| `grim_kick_disabled` | Security, Grim oder `grim_kick_enabled` aus |
| `invalid_player` | ungültiger Name |
| `clock_rollback` | Uhr liegt mehr als 5 s hinter der gespeicherten Höchstmarke oder ein Ereignis liegt in der Zukunft |
| `learning_phase_inactive` / `learning_phase_active` | keine Lernphase (z. B. Grim-JAR fehlt) bzw. die 7 Tage laufen noch |
| `player_session_unknown` | keine Join-Sitzung, Spieler abgemeldet oder unbekannt |
| `bedrock_prefix_unknown` | Floodgate-Config vorhanden, aber Präfix nicht lesbar |
| `bedrock_floodgate_prefix` | Name beginnt mit „.“ oder dem konfigurierten Präfix |
| `bedrock_floodgate_uuid` | UUID beginnt mit `00000000-0000-0000-` |
| `bedrock_geyser_detected` | Geyser-/Floodgate-Zuordnung im Log |
| `bedrock_bridge_reported` | Bridge meldet floodgate/geyser true oder platform bedrock |
| `java_unconfirmed_no_uuid` | keine authentifizierte UUID |
| `java_unconfirmed_uuid_version` | UUID nicht Version 4 (Offline-/Proxy-UUID) |
| `java_unconfirmed_offline_mode` | `online-mode` nicht ausdrücklich true |
| `client_context_missing` | kein Bridge-Kontext dieser Sitzung von höchstens 60 s Alter |
| `java_unconfirmed` | platform nicht „java“, floodgate/geyser nicht ausdrücklich false oder UUID weicht ab |
| `bypass_unconfirmed` | ops.json fehlt oder ist ungültig, exempt/op nicht ausdrücklich false |
| `bypass_operator` / `bypass_exempt` | Operator laut ops.json bzw. Bridge meldet exempt/op |
| `ping_unconfirmed` / `ping_high` | Ping fehlt bzw. liegt über 300 ms |
| `server_lag` | „Can't keep up!“ in den letzten 300 s, TPS < 19 oder MSPT > 50 |
| `lag_unconfirmed` | keine TPS-Probe von höchstens 60 s Alter |
| `join_grace` / `respawn_grace` / `world_change_grace` | weniger als 30 s seit Join, Respawn oder Weltwechsel des Spielers |
| `world_state_unknown` | Laufzeitwurzel fehlt, Befehlsdatei unlesbar oder IO-Fehler |
| `world_change_active` | Weltsperre, Papierkorbjournal, Aktivierungsreservierung, Pending-Slot oder Weltbefehl in der Warteschlange |
| `backup_active` | Backup-/Restore-/Export-Sperre |
| `server_state_unconfirmed` | Controllerzustand nicht `running` |
| `no_evidence` | keine verwertbaren Verstöße (300-s-Horizont, aktuelle Sitzung, außerhalb der Schonzeiten) |
| `event_stale` | jüngster Verstoß älter als 10 s, z. B. nach Neustart oder Cursor-Rückstand |
| `insufficient_windows` | weniger als 3 verschiedene 30-s-Fenster (an „jetzt“ ausgerichtet) im 300-s-Horizont |
| `insufficient_check_families` | weniger als 2 Familien (combat, movement, packet, world; unbekannte Checks zählen nicht) |
| `context_confirmed` | alles bestätigt → `ready: true` |

Danach prüft `evaluate_grim_sanction` weiter wie bisher: Regel- und Spieler-Cooldown (Reservierung vor RCON), Online-Prüfung per RCON `list`, dann `kick <Spieler> …`.

### Lernphase

Persistiert in `security/sanction-learning.json` mit `started_epoch`, `last_seen_epoch` (Höchstmarke) und `start_reason`. Sie **startet** bei der ersten Beobachtung mit Profil balanced oder strict, eingeschalteter Security und Grim, Nicht-Vanilla-Server und aktiver Grim-JAR. Beobachtet wird bei jedem Statuslauf (`events_status`, also auch bei prepare und im 30-s-Controllerpoll) und im Gate. Während der 7 Tage wird nur beobachtet und protokolliert, es gibt keine Kicks.

Die Lernphase **startet neu**, wenn zwischendurch einer der folgenden Zustände beobachtet wurde: Profil off, Security oder Grim aus, Vanilla, oder keine aktive Grim-JAR (entfernt, deaktiviert, neu installiert). Ein Wechsel von balanced auf strict startet sie nicht neu, ebenso wenig ein Grim-Update ohne beobachtete Lücke. Off schaltet damit nur Schutz ab und setzt nichts Gefährliches frei.

Zeit kommt über die injizierbare Funktion `security_now()`. Liegt die Uhr hinter der Höchstmarke, gilt `clock_rollback`; es wird nichts geschrieben und gesperrt, bis die Uhr die Marke wieder erreicht. Wiederherstellen lässt sich das bewusst über Profil off und danach wieder an, was die Lernphase neu startet. Ein Sprung der Uhr nach vorn wird nicht erkannt (offen).

### Tests

Neue Suite `tests/test_security_etappe3.py` mit 52 Tests: jede Sperrbedingung oben einzeln, dazu genau ein Positivfall (strict + Schalter → genau ein `kick Alice …`, kein ban/say/tellraw, Ereignis `autokick_executed`). Außerdem Ereignisse innerhalb der Schonzeit, Horizont, Logwiederholung nach Neustart, Persistenz und Neustart der Lernphase, Cooldown inklusive Mindestwert und Status. Alle Pfade (Datenwurzel, RUNTIME_DATA_DIR, BACKUP_DIR, Steuer-/Pending-/Befehlsdateien) zeigen auf `.hasec-tmp`, Netz und RCON sind gesperrt bzw. simuliert. Sie war zunächst rot (52 Fehler, API fehlte) und ist jetzt grün.

Gezielt grün: Etappe 3 52, Etappe 1 25, Etappe 2 46, Fix E 23, Security 44, Bedrock 7, Admin gruppiert 12. **Keine Alttests geändert.** Die bestehenden Simulationen `sanction_context_ready=True` funktionieren weiter, weil das Gate nur positionsweise aufgerufen wird und bool-Rückgaben akzeptiert werden. Den Etappe-2-Test „kein Profil kickt“ besteht die echte Grenze, weil dort keine Lernphase und keine Kontextdaten vorliegen. Den Volltest übernimmt HASEC.

### Offene Annahmen

- **Linux, Home Assistant, Live-Server, echte Grim-Logformate und Floodgate-/Geyser-Laufzeit sind ungetestet.** Die Log-Muster (User Authenticator, joined/left, Can't keep up, Geyser/Floodgate) stammen aus dem Bestand bzw. üblichen Paper-Formaten und sind nicht live geprüft.
- **Die Bridge-Ereignisse `player_context`, `player_respawn`, `player_world_change` und `server_performance` sind im Bestand nicht belegt.** Bisher sendet HAMinecraftBridge nur `block_break`. Solange das Bridge-Plugin sie nicht liefert, bleiben Java-Bestätigung, Bypass-Freiheit (grim.exempt), Ping und TPS unbestätigt. **Damit bleibt die Sanktion im Live-Betrieb vorerst immer gesperrt** (Gründe `client_context_missing`, `bypass_unconfirmed`, `ping_unconfirmed` bzw. `lag_unconfirmed`). Respawn und Weltwechsel je Spieler sind ohne Bridge nicht erkennbar.
- Mit Floodgate verknüpfte Konten tragen Java-UUIDs. Ohne ausdrückliche Bridge-Angabe `floodgate: false` gibt es deshalb keine Java-Bestätigung.
- Proxy-Betrieb (Velocity/Bungee, online-mode=false) bleibt gesperrt.
- Logzeiten gelten als Ortszeit des Containers ohne Datum. Angenommen wird, dass `latest.log` täglich rotiert; Sommer-/Winterzeitwechsel ist nicht gesondert behandelt (im Zweifel veraltet → keine Sanktion).
- Der Controller fragt den Security-Status nur alle 30 s ab (`SECURITY_POLL_INTERVAL_SECONDS`). Grim-Ereignisse sind bei der Verarbeitung deshalb oft älter als 10 s, sodass die Frischebedingung häufig nicht erfüllt ist (keine Sanktion). Eine kürzere Abfrage wäre eine eigene Entscheidung.
- `BACKUP_DIR` wird aus der Umgebung gelesen; ist er im Statusprozess nicht exportiert, gilt `<Datenwurzel>/backups` (Default von common.sh).
- Eine Profil-/Lernphasen-Anzeige im UI braucht erst die Mockup-Freigabe des Owners. Der Status enthält dafür nur lesend `sanction_context` (Lernphase, Policy, Grenzwerte, Codes) sowie `punishments.addon_kick_blocker = sanction_context_per_player`.

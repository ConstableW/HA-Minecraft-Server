# Anticheat-Etappe 1 – Vertrauenswürdige Grundlagen

H1–H5, SHA-512-Prüfung und gemeinsamer Sanktionspfad sind implementiert. **Alle drei betroffenen Suiten sind grün: 44 Security-, 23 Fix-E- und 25 Etappe-1-Tests.** Die zwei zuvor widersprüchlichen Alttests wurden nach ausdrücklicher Freigabe in HASEC-Nachricht #1 an das neue Sollverhalten angepasst und um Gegenproben ergänzt. Die vollständige Projektprüfung übernimmt HASEC.

`S` bezeichnet `minecraft-java/rootfs/usr/local/lib/ha-minecraft/security.py`; `T` bezeichnet `tests/test_security_etappe1.py`. Weitere Ergebnisdateien: die zwei freigegebenen Alttests in `tests/test_security.py` und `tests/test_security_fix_e.py`, Einbindungskommentar `tests/run.sh:77`, die freigegebene A3-Korrektur in `docs/fixes/fix-e.md` und der laufende Arbeitsstand `docs/arbeitsstand/ord-hassos-anticheat-etappe1.md`. Keine UI-Dateien oder Paketoptionen geändert, keine Git-Schreibaktionen.

## H1 – Bridge-Chatfälschung

**Ursache:** Unverankerte Suche nach `HAMinecraftBridge`, `block_break` und JSON innerhalb beliebiger Logzeilen ließ Chat, `/say`, Befehle und fremde Plugin-Präfixe passieren.

**Änderung:** `S:604` akzeptiert bekannte Server-/Plugin-Loghüllen. `S:2067` verlangt unmittelbar danach `[HAMinecraftBridge] ` und einen vollständigen JSON-Inhalt vom Typ `block_break`. `<Name>`, `[Server]`, fremde Plugin-Präfixe, Async-Chat und präfixlose Zeilen werden verworfen. Bekannte kurze Paper-Hüllen `[HH:MM:SS INFO]:` sowie lange Hüllen mit `Server thread`, `ServerMain`, `GrimAC` oder `HAMinecraftBridge` werden erkannt; unbekannte Hüllen nicht.

**Test:** `test_h1_bridge_accepts_plugin_rejects_chat` (`T:55`): sechs Fälschungsvarianten abgewiesen, echte Plugin-Zeile gezählt. Vor Korrektur rot.

## H2 – Bridge-Wiederholung

**Ursache:** Quellzeilen wurden mit SHA-256 gehasht, gespeicherte Ereignisse enthielten jedoch neu erzeugtes JSON. Die Hashes konnten nicht übereinstimmen.

**Änderung:** `S:2075`/`S:2104` verwenden für Lesen und Schreiben ausschließlich SHA-256 der originalen Logzeile. `bridge_seen` liegt im Xray-Zustand, getrennt von der löschbaren Ereignisanzeige. Der komplette Poll steht unter der bestehenden Prozess-/Threadsperre. Verarbeitungsgrenzen lassen noch nicht verbuchte Identitäten für den nächsten Poll übrig.

**Tests:** `test_h2_bridge_two_polls_one_event_even_after_clear` (`T:67`), `test_h2_bridge_limit_does_not_lose_remaining_events` (`T:75`). Beide vorher rot.

**Grenze:** Die vorhandene Tail-Auswertung bleibt auf 750 KB bzw. 3000 Zeilen begrenzt. Identische Logzeilen werden innerhalb dieses Fensters konservativ als dasselbe Ereignis behandelt, auch wenn zwei echte Vorkommnisse bytegleich sind. Es gibt keine vom Plugin gelieferte eindeutige Ereignis-ID. Ein vollständiger Xray-Reset oder Verlust der Zustandsdatei entfernt auch die Wiederholungserkennung. Ein Prozessabbruch zwischen Ereignisschreiben und Identitätspersistenz ist keine absturzfeste Datenbanktransaktion.

## H3 – Vertrauenswürdiger Laufzeitstatus

**Ursache:** Suche nach Grim-Schlüsselwörtern in beliebigem Chat; `packet_manager_active is not False` behandelte auch `None` als gesund.

**Änderung:** `S:614` und `S:637` werten nur unmittelbar zugeordnete Grim-/Servermeldungen aus. Auch Update-Meldungen werden an der Quelle geprüft. `S:705` verlangt einen positiv bestätigten PacketManager. Ohne Bestätigung bleiben `healthy` und `runtime_compatible` auf `None`, `runtime_detection` auf `unknown`; echte Fehler bleiben negativ.

**Tests:** `test_h3_chat_cannot_make_runtime_healthy` (`T:85`), `test_h3_unknown_packet_manager_is_not_healthy` (`T:95`) waren vorher rot. `test_h3_real_startup_and_error` (`T:104`) und `test_h3_update_log_ignores_chat` (`T:111`) prüfen echte Meldungen und Update-Fälschung. Der bestehende Test `test_grim_runtime_errors_override_enabling_line` besteht ebenfalls.

## H4 – Kompatible Builds und Quellenrangfolge

**Ursache:** Nach erfolgreichem Beta-Versionsmatch wurde bei fehlendem kompatiblem Stable ein globaler Stable aus einer anderen Zielversion eingesetzt. Versionssuche bevorzugte außerdem die erste Purpur-Zeile gegenüber späteren Startmeldungen; Update-Logs konnten Katalogdaten überschreiben, auch erneut im Statuspoll.

**Änderung:** `S:546` wählt Stable und Available ausschließlich aus Builds der Zielversion. `S:794` meldet einen Fehler, wenn kein kompatibler Build nach Kanal-/Betaoption erlaubt ist. Unbekannte Zielversion führt ebenfalls zu keinem Download. Die bestehende Option `grim_auto_compatible_beta` (Fallback weiterhin True) bzw. Kanal `beta` erlaubt eine passende Beta. Verbotene Beta führt nie zu einem inkompatiblen Stable-Ersatz.

`S:530` bevorzugt eine explizite Minecraft-Version; für `LATEST` gewinnt die letzte vertrauenswürdige Startmeldung unabhängig von Purpur-/Minecraft-Format. Erfolgreiche Katalogdaten haben in `prepare_grim` Vorrang vor Update-Logs. `latest_available_source` (`S:866`) erhält die Herkunft im Zustand; `get_security_status` (`S:2970`) respektiert sie ebenfalls. Ältere gespeicherte Daten mit `download_source=modrinth` werden mit berücksichtigt.

**Tests:**
- `test_h4_beta_only_never_falls_back_to_incompatible_stable` (`T:137`), vorher rot.
- `test_h4_compatible_beta_allowed_by_existing_option` (`T:148`).
- `test_h4_no_compatible_or_unknown_target_does_not_download` (`T:153`), vorher rot.
- `test_h4_latest_uses_last_trusted_startup_not_old_purpur_or_chat` (`T:161`), vorher rot.
- `test_h4_catalog_takes_precedence_over_old_update_log` (`T:167`), vorher rot.
- `test_h4_status_refresh_preserves_catalog_over_log` (`T:172`), separat rot reproduziert und behoben.

**Offene LATEST-Grenze:** Kein allgemeiner Versionsquellen-Umbau. Wenn `LATEST` eingestellt ist und ausschließlich ein altes `latest.log` vorliegt, kann dessen letzte Startmeldung weiterhin die zuletzt gestartete statt der künftig gestarteten JAR beschreiben. Keine zusätzliche aktive Server-/JAR-Metadatenquelle eingeführt. Ohne irgendeine erkannte Zielversion wird nicht installiert. Ohne erreichbaren Katalog bleibt eine vertrauenswürdige Grim-Update-Logmeldung eine als `grim_log` markierte Informationsquelle; sie löst keinen Download aus. Ein gespeicherter Katalog wird durch Statuspolls nicht eigenständig neu abgefragt.

## H5 und gemeinsamer Sanktionspfad

**Ursache:** Der direkte VL-Weg erhielt die bereits ermittelten Fehlalarmkontexte nicht. Kombinationsregeln und VL hatten separate Schalter-/Entscheidungslogik. Eine manuell angelegte Xray-Regel konnte zudem den Kombinationsweg erreichen.

**Änderung:** `evaluate_grim_sanction` (`S:1549`) ist die gemeinsame Entscheidung für beide Wrapper (`S:1617`, `S:1621`). Sie prüft Security-/Grim-Schalter, `grim_kick_enabled` mit Fallback **False**, globalen Autokick, Fehlalarmkontexte, VL-Schwelle oder passende aktive Regel, Regel-/Spielercooldown und Onlinezustand. Unter derselben Prozesssperre werden Cooldowns vor RCON reserviert. Pro Aufruf entsteht genau ein Entscheidungsereignis mit Grund. Der Pfad führt ausschließlich `kick` aus; keine automatischen Bans.

`S:1437` übernimmt explizite `lag`, `bedrock`, `teleport`, `bypass`-Flags aus vertrauenswürdig geparsten Grim-Details zusätzlich zu den vorhandenen Vertrauensfaktoren. `S:1772` reicht dieselben Kontexte an VL und Kombinationsfenster weiter. `S:1396` erkennt das übliche Bedrock-Punktpräfix auch ohne separate Geyser-Logzeile. Kontextsperren können nicht durch `block_on_false_positive_context=false` umgangen werden. Xray-Checks werden im gemeinsamen Pfad unabhängig von Schwelle oder Regel abgewiesen; normale Xray-Beobachtungen bleiben ausschließlich Statistik/Alarm.

**Tests:**
- `test_h5_threshold_and_combination_share_context_guards` (`T:200`): Lag, Bedrock, Teleport, Bypass auf beiden Wegen gesperrt.
- `test_h5_recorded_context_reaches_both_paths` (`T:213`): Logparser → Verarbeitung → beide Wege, vorher fehlende Weitergabe.
- `test_h5_bedrock_player_never_kicked` (`T:227`), vorher rot.
- `test_h5_both_paths_obey_missing_false_and_global_switch` (`T:235`), vorher rot für Kombination.
- `test_h5_threshold_and_combination_share_one_kick_cooldown` (`T:255`) und `test_h5_combination_can_kick_when_all_guards_pass` (`T:266`).
- `test_h5_each_attempt_records_exactly_one_decision` (`T:271`).
- `test_h5_failed_rcon_reserves_shared_cooldown` (`T:282`).
- `test_h5_context_cannot_be_overridden_by_rule` (`T:291`).
- `test_xray_observations_and_rules_never_kick` (`T:301`): Beobachtungen, manuelle Xray-Regel und direkter VL-Aufruf mit Xray-Check; vorher rot.

**Erkennungsgrenze:** Der Pfad sperrt bekannte/übergebene Kontexte. Er implementiert keine neue Live-TPS-/Teleport-/Berechtigungsabfrage. Lag/Teleport/Bypass, die die Quelle nicht meldet, lassen sich daraus nicht erkennen. Bedrock mit abweichendem Namenspräfix benötigt den bereits vorhandenen Geyser-/Floodgate-Kontext oder explizite Meldung. Eigene Plugin-Punishments werden nicht umgeschrieben.

## SHA-512 für Plugin-JARs

**Ursache:** Modrinth lieferte SHA-512, doch es wurden nur Dateigröße, ZIP-Struktur und Pluginname geprüft.

**Änderung:** `S:408` verlangt genau 128 hexadezimale Zeichen, berechnet SHA-512 über die heruntergeladene Datei in Blöcken und vergleicht vor allen Installationsschritten. `S:811` übergibt den Kataloghash. Fehlender/ungültiger Hash oder Abweichung führt zum Fehler, der bestehende Fehlerpfad verwirft die Download-Datei. Aktive JAR und installierte Versionsmetadaten bleiben erhalten. Fehler werden nun auch bei bereits vorhandener JAR im Ergebnis gemeldet.

**Entscheidung:** Fehlender SHA-512 ist ein Installationsfehler, nicht nur eine Warnung. Eine neue ausführbare JAR ohne nachprüfbare Katalogintegrität wird nicht installiert; kein stiller Fallback auf ungeprüfte Dateien oder schwächere Hashes. Bereits installierte/deaktivierte JARs werden nicht nachträglich als neu heruntergeladene Artefakte behandelt.

**Tests:** `test_hash_correct_installs` (`T:179`), `test_hash_wrong_missing_or_malformed_keeps_existing_jar` (`T:186`). Der negative Test war vor Korrektur rot; er prüft Fehler, unveränderte aktive Bytes/Version und entfernte Download-Datei. Netzwerk und Download werden simuliert, die Hash- und JAR-Prüfung selbst bleiben echt.

## Prüfstand und notwendige Folgearbeiten

Windows, Python 3.12; `PYTHONDONTWRITEBYTECODE=1`, `TEMP` und `TMP` zeigen auf `.hasec-tmp/`. `python` statt Windows-Store-Alias `python3`; keine WSL-Bash. Neue Tests sperren `urlopen` grundsätzlich. Keine Installation, keine Testbereinigung.

- `python tests/test_security_etappe1.py`: **25/25 grün**, letzter Lauf 0,697 s.
- `python tests/test_security_fix_e.py`: **23/23 grün**, 2,815 s. `test_a3_bedrock_name_kept_through_uuid_score_and_kick` (`tests/test_security_fix_e.py:139`) erhält die getrennte Namens-/UUID-Prüfung: `.Alice` oberhalb der VL-Schwelle führt zu keinem RCON-Aufruf und zur Entscheidung `false_positive_context`; anschließend führt `Alice` bei ebenfalls überschrittener Schwelle und aktiviertem Kick-Schalter zu genau einem Java-Kick.
- `python .hasec-tmp/run_security_retained.py`: vollständige Suite `tests/test_security.py`, **44/44 grün**, 0,513 s. Der Runner bewahrt ausschließlich temporäre Verzeichnisse auf und sperrt Netzwerkzugriffe; alle Testassertionen laufen unverändert. `test_xray_bridge_log_observations_are_collected` (`tests/test_security.py:379`) prüft jetzt zuerst dieselbe Bridge-Nutzlast ohne Header sowie als Chat: jeweils 0 Ereignisse. Mit gültigem Server-Logheader folgt genau 1 Ereignis und der vorhandene Spielerstatusnachweis.
- Die beiden früher roten Erwartungen sind damit aufgelöst. In dieser Fortsetzung ausschließlich diese beiden Testkörper und Bericht/Arbeitsstand angepasst; keine Produktionsausnahmen, keine abgeschwächten Sperren, kein Test entfernt.
- Paketdefaults außerhalb der Grenzen bleiben unverändert: `minecraft-java/config.yaml:68` (`true`) und `minecraft-java/rootfs/usr/local/lib/ha-minecraft/options_config.py:171` (`True`). Der interne Fallback in security.py war bereits False und wird nun von beiden Sanktionswegen verwendet. Geladene Paketdefaults können weiterhin explizit True übergeben; der globale Autokick ist separat standardmäßig aus.
- Vollständiges `bash tests/run.sh` nicht gestartet; HASEC führt es aus. Nicht live geprüft: Linux-Prozesssperre, Minecraft/Paper/Purpur/Grim-/Bridge-Logvarianten, RCON, echte Modrinth-Downloads, Home-Assistant-Ingress und erste Installation mit LATEST. Windows-Threads/Prozesse werden von den bestandenen Fix-E-Paralleltests abgedeckt.

## Erfahrungen

E3 angewendet: alle Textänderungen ausdrücklich UTF-8. E1/E2 (Geräte-/Launcher-Recherche) und E4 (Node/SQLite) passen hier nicht. Neue Erkenntnis: generierte ZIP-/JAR-Hashfixtures brauchen feste Archivzeitstempel, sonst können getrennt erzeugte, fachlich gleiche Fixtures unterschiedliche Hashes haben.

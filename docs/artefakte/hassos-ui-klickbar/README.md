# Klickbares Ingress-Mockup

`hassos-ui-klickbar.html` per Doppelklick öffnen. Alle Ressourcen, Beispieldaten,
CSS und JavaScript sind eingebettet. Kein Server, keine externen Schriften,
Bilder oder Netzwerkaufrufe erforderlich.

Oben: Admin/Nicht-Admin und Normal/Fehler/Leer für den jeweils gewählten Reiter.
Der Zustand bleibt je Reiter beim Wechsel erhalten. „Beispieldaten zurücksetzen“
setzt die lokale Simulation zurück. Die HA-Seitenleiste ist Dekoration.

## Belegte Reiter

Alle Quellen unten liegen in
`minecraft-java/rootfs/usr/local/lib/ha-minecraft/plugin_browser.py`.
Die 13 Reiter und ihre Reihenfolge stammen aus `PluginBrowser.render_index`.
Es gibt keinen Reiter mit ungeprüfter Platzhalterstruktur.

| Reiter | Belegt durch Funktion/Bereich |
| --- | --- |
| Dashboard | `PluginBrowser.render_index`, `render_security_panel`, `render_bedrock_panel`, `render_playit_panel`, `render_player_user_panel` |
| Spieler | `render_player_intelligence_panel`, `render_challenge_profiles_panel` |
| Spieler & Rechte | `render_permissions_panel` |
| Challenges | `render_challenges_panel`, `render_challenge_builder` |
| Security | `render_security_panel(show_moderation=True)` |
| Alerts | `render_security_alerts_panel` |
| Kickconfig | `render_kickconfig_panel`, `render_kickconfig_detail` |
| Systemmessages | `render_systemmessages_panel` |
| Backup | `render_backup_panel` |
| Welten | `render_worlds_panel` |
| Plugins | `PluginBrowser.render_index`, `jar_panel`; zusätzlich `plugin_browser_jar.py:jar_plugin_descriptor` |
| Mods | `PluginBrowser.render_index`, `jar_panel` |
| Admin | `render_admin_gate`, `render_autorefresh_panel`, `render_security_panel`, `render_player_admin_panel`, `render_config_panel` |

Challenges übernimmt die maßgebliche Codestruktur: Aktiv zeigt Karten mit
Profil/Status/Fortschritt; Geplant hat Challenge/Status/**Validierung**/Start/Ende/
Ziele/Gewinner/Aktion; Vergangen hat an dritter Stelle **Archiv**. Einstellungen
und der administrative Challenge Builder sind enthalten. Konfiguration liegt
im Reiter Admin. Plugins und Mods verwenden den vorhandenen JAR Explorer.

## Gestrichelt als NEU markiert

- Plugins: Version, erweiterter Aktiv-/Deaktiviert-Status, Neustarthinweis,
  Ersetzen mit „Vorversion sichern“, Deaktivieren/Wiederaktivieren und
  Nicht-Admin-Ansicht ohne Upload-/Änderungsaktionen.
- Admin-Konfiguration: Feldfehler, „Änderungen anzeigen“ mit Vorher/Nachher,
  getrennte Ergebnisse „Gespeichert“ und „Supervisor übernommen/fehlgeschlagen“
  sowie erneute Übernahme.
- Spieler & Rechte: Ergebnis je Account, rote Rückmeldung bei partial/failed,
  „Permission zuweisen“ statt „Parken“, erkannte direkte/geerbte Gruppenrechte.
- Fehlerbanner mit „Erneut versuchen“: vorgeschlagene Darstellung; die Texte
  sind Beispielszenarien und keine wörtlichen Backend-Fehlermeldungen.

## Klickflüsse zum Ausprobieren

- Plugins → Deaktivieren → Wiederaktivieren → Ersetzen → Vorversion sichern.
  Änderungen bleiben beim Reiterwechsel erhalten; Neustarthinweis erscheint.
- Admin → Max Spieler ändern → Änderungen anzeigen → Konfiguration speichern.
  Im Fehlerzustand zuerst den Feldfehler korrigieren; anschließend schlägt die
  Supervisor-Übernahme sichtbar fehl. „Erneut übernehmen“ simuliert den Erfolg.
- Spieler & Rechte → Sync-Ergebnis teilweise/fehlgeschlagen auswählen →
  Account-Ergebnisse prüfen oder eine Profilgruppe zuweisen.
- Spieler → Spielernamen → Spielerakte; Tabellenköpfe sortieren die jeweilige Spalte.
- Challenges → Bearbeiten; Kickconfig → Kombination → Detaildialog.
- Dashboard → Kick all → bestätigen → Welt auswählen → Welt wechseln.
  Welt und Welt-ID ändern sich lokal; Neustart wird ohne Spieler freigegeben.
- Weitere Aktionen zeigen lokale Bestätigungsdialoge oder Toasts.

## Bekannte Abweichungen

Der Owner-Screenshot lag nicht vor. HA-Rahmen und Unicode-/SVG-Icons sind eine
Annäherung; die Schrift ist eine lokal verfügbare Systemschrift. Add-on-Farben
(#111, #1b1b1b, #333, #1f6fa8), Komponenten und Basisabstände stammen aus dem
Original-CSS. Zusätzliche Regeln begrenzen Tabellen auf kleinen Displays und
formatieren Mockup-Markierungen/Dialoge. Native Dateiauswahltexte hängen vom
Browser und dessen Sprache ab.

Alle Namen, Versionen, Zeitstempel und Ergebnisse sind feste Beispieldaten.
Originalseiten werden teilweise als Dialog dargestellt (Spielerakte, Regeln,
Challenge-Bearbeitung). Allgemeine Aktionen sind Toast-/Dialogsimulationen;
sie modellieren keine vollständige Server-Datenhaltung. Dateiinhalt wird nicht
gelesen, Backups/Downloads werden nicht erzeugt. Konfigurationsprüfung zeigt
beispielhafte Feldvalidierung und ersetzt nicht die vollständige Backendprüfung.
Browser-Neuladen verwirft Änderungen. Kein Produktcode wurde geändert.

## Arbeitsstand und Prüfungen – Lauf 2 abgeschlossen

Ziel: ein vollständiges, eigenständiges, klickbares Mockup im echten Add-on-Stil.
Übernommener Stand: 52 eingebettete Originalansichten (13 × 2 Rollen × Normal/Leer),
Fehlerzustände und Klicklogik. Fortgesetzt statt neu erstellt.

Geändert: `hassos-ui-klickbar.html` – Spielersortierung berücksichtigt jetzt die
angeklickte Spalte (Onlinezeit numerisch); Dashboard-Weltwechsel aktualisiert
Auswahl, Welt und Welt-ID. Diese Klickflüsse hatten zuvor nur unvollständige
Wirkung. README um Belege, Bedienung, Abweichungen und Prüfungen vervollständigt.

Bestanden:
- `node --check` für das eingebettete JavaScript.
- Chromium/Playwright direkt über `file://`: alle 78 Kombinationen aus
  13 Reitern × 2 Rollen × 3 Zuständen, ohne Konsolenfehler/Netzwerkaufrufe.
- Plugin deaktivieren/wiederaktivieren/ersetzen inklusive Sicherungsoption;
  ausgeblendete Upload-/Löschaktionen für Nicht-Admins.
- Rechte-Teilfehler, Spielerakte, Challenge-/Kickconfig-Dialoge, Escape.
- Konfigurationsvergleich, Erfolg, Feldfehler, Supervisor-Fehler und Wiederholung.
- Weltwechsel nach Kick all und Sortierung nach Onlinezeit.
- Desktop-Screenshot der Pluginansicht visuell geprüft; bei 390 px Breite kein
  horizontaler Dokumentüberlauf in der Pluginansicht (Tabelle intern scrollbar).

Playwright war nicht vorhanden und wurde nur in `.hasec-tmp/` installiert;
auch Browser, Testskript und Prüfbild liegen dort, nicht im Ergebnis.
Ein erster Syntaxprüfaufruf über Python scheiterte an Windows-Textkodierung;
die direkte Node-Prüfung bestand. Keine vollständige Projekttestsuite gestartet,
da ausschließlich das HTML-Mockup betroffen ist. Andere Browser und ein echter
Home-Assistant-Ingress wurden nicht geprüft.

Entscheidung: Arbeitsstand hier statt unter `docs/arbeitsstand/`, weil die
abschließende Auftragsgrenze nur diesen Artefaktordner erlaubt. Ein vorheriger
Arbeitsstand unter dem genannten Pfad war nicht vorhanden. Schwarzes Brett und
Architect-Rückfragewerkzeuge waren in dieser Sitzung nicht verfügbar.

Offen: optische Abnahme durch den Owner; kein technischer Blocker.
Nächster Schritt: HTML öffnen und den Soll-Entwurf beurteilen. Produktumsetzung
ist nicht Teil dieses Auftrags und bleibt von der Mockup-Freigabe abhängig.

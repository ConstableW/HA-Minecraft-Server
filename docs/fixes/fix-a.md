# Fix A – Plugin-Browser

Stand: 27.11.2026, Fortsetzung des unterbrochenen ersten Laufs.
Pfadkuerzel L: `minecraft-java/rootfs/usr/local/lib/ha-minecraft`.

## Befund 1: Ausfuehrbare JARs ohne Adminrechte veraenderbar (hoch)

**Problem/Ursache:** Upload und Loeschen erreichten zuvor ihre Dateisystemoperationen ohne `PluginBrowser.is_admin`. Betroffene Stellen im Ergebnis: `L/plugin_browser.py:4560` (upload), `:4586` (delete); bestehende Adminerkennung `:3591`. Die README beschrieb JAR-Verwaltung fuer normale Nutzer. Das erlaubte das Einbringen/Ersetzen von Servercode und das Entfernen von Plugins/Mods.

**Aenderung:** `require_jar_admin` (`:3606`) nutzt die vorhandene Adminerkennung (HA-Adminheader, konfigurierte Benutzer-Allowlist, signiertes Passwort-Cookie). Upload und Loeschen pruefen vor Lesen des Uploadbodys, Anlegen von Ordnern oder Dateiaenderungen. Verweigerung: HTTP 403 mit klarer JSON-Fehlermeldung. Deaktivierung (`:4448`) sowie HTML-Security-Reconcile/Grim-Beta (`:3375`) nutzen dieselbe Pruefung; zuvor vorhandene Rechtepruefungen lieferten dort HTML mit HTTP 200. Die weiteren API-Wege fuer Reconcile, Anti-Xray und Grim-Install/Update/Enable/Disable/Beta waren bereits adminpflichtig mit 403. Konfigurations-, Backup-, Welt- und Bedrock-Verwaltung haben ebenfalls bereits Adminpruefungen. Es gibt keine neue Konfigurationsoption. README-Rechtepassage `minecraft-java/README.md:275` korrigiert. Keine weitere widersprechende Rechtepassage unter docs gefunden.

**Test:** `tests/test_security.py:623` ergaenzt echte GET-/POST-Dispatcher mit echter Adminerkennung und Dateizugriffen; nur Dashboarddarstellung und Optionsquelle isoliert. Nachweis fuer Plugins/Mods und unbekannten Ordner-Fallback: Nicht-Admins koennen weder neue JARs hochladen noch bestehende ersetzen/loeschen; keine Uploadreste, kein vorzeitiges Lesen des Bodys oder Anlegen des Zielordners. HA-Admin, Allowlist und gueltiges Cookie duerfen weiterhin hochladen, ersetzen und loeschen. Deaktivieren, Security-JAR-Aktionen und weiterhin erlaubter Download ebenfalls abgedeckt. Roter Regressionstest laut Arbeitsstand des ersten Laufs: 33 fehlgeschlagene Unterfaelle vor Fix. In dieser Fortsetzung nach Fix 42/42 Tests gruen, nach Helfertest 43/43.

**Restrisiko:** Vertrauen in die vorhandenen weitergeleiteten HA-Header bleibt unveraendert; keine neue Authentifizierungsschicht. Kein Live-Test gegen Home Assistant oder laufenden Minecraft-Server. Sichtbare Schaltflaechen bleiben unveraendert und koennen im Usermodus eine 403-Antwort ausloesen. Die nicht freigegebenen UI-Anpassungen des ersten Laufs wurden zurueckgenommen; ein UI-Umbau benoetigt gesonderte Mockup-Freigabe.

## Befund 2: Grosser, stark gekoppelter Plugin-Browser (mittel)

**Problem/Ursache:** `L/plugin_browser.py` vereint Parsing, Dateizugriffe, Rendering, Fachaktionen und HTTP-Handler; die Handler greifen auf zahlreiche globale Pfade und dynamisch geladene Module zu. Eine komplette Aufteilung ohne breitere Integrationstests waere fuer diesen Sicherheitsfix zu riskant.

**Aenderung (teilweise):** `safe_plugin_name`, `jar_plugin_descriptor` und `parse_multipart` unveraendert nach `L/plugin_browser_jar.py:10` ausgelagert. Keine Konfiguration und kein veraenderlicher Browserzustand im neuen Modul. Re-Exporte in `L/plugin_browser.py:20` erhalten die bisherigen Funktionsnamen. `PluginBrowser` und `main` bleiben am bisherigen Ort. Laden relativ zu `__file__` nach bestehendem importlib-Muster funktioniert auch beim Import ueber einen Dateipfad ohne gesetzten PYTHONPATH. Das Dockerfile uebernimmt das Modul bereits mit `COPY rootfs /`; keine Packaging-Aenderung noetig. Das importierte Modul braucht kein Ausfuehrungsbit.

**Test:** Vor und nach Extraktion jeweils `python -B tests/test_security.py`: 43 Tests, alle gruen, keine uebersprungen. Helfertest prueft Dateinamen, Bukkit-/Paper-Deskriptoren, fehlenden Deskriptor und ungueltiges ZIP; die Uploadtests pruefen weiterhin den ausgelagerten Multipart-Parser. Separater Packaging-/Import-Smoke-Test mit beiden Dateien in `.hasec-tmp/` erfolgreich: Re-Export, Handler und main vorhanden. Docker-COPY-Anweisung lesend geprueft. Kein Docker-Image gebaut; voller Projektprueflauf erfolgt durch HASEC.

**Restplan/Restrisiko:** Die Handlerklasse bleibt gross. Naechste eigenstaendige Schritte: Pfad-/Dateioperationen mit explizitem Kontext kapseln, Rendering nach Fachbereichen auslagern, dann HTTP-Routing von Fachaktionen trennen. Vor jedem Schritt bestehende Importnamen und Patchpunkte sowie Fehler-/Erfolgsantworten absichern. Kein solcher Folgeumbau ist Bestandteil dieses Ergebnisses.

## Best-guess-Entscheidungen

- Eine zentrale JAR-Rechtepruefung an den Aktionen statt allein im Dispatcher verhindert Umgehung durch weitere Aufrufwege. Bestehende Adminerkennung bleibt verbindlich.
- JSON fuer die ausdruecklich beauftragte 403-Fehlerantwort nutzt vorhandene HTTP-Helfer und benoetigt keinen Umbau des Dashboards.
- Sichtbare UI-Aenderungen des Vorgaengers zurueckgenommen, weil keine Mockup-Freigabe dokumentiert ist.
- Nur zustandsfreie JAR-/Upload-Helfer ausgelagert: zusammenhaengender, risikoarmer Teilschritt ohne Aenderung der globalen Pfad-/Test-Patchpunkte.
- Bestehenden Security-Testaufbau portabel gemacht: beim Laden Module im lokalen Bibliothekspfad aufloesen, Pfadvergleiche mit Path formulieren. Ohne Sibling-Import fiel der optionale world_manager weg (falsche Gross-/Kleinschreibung des Weltordners), danach scheiterte derselbe Test an Windows-Backslashes. Keine Aenderung des Security-Produktcodes.
- Kein neues Testskript: Ergaenzung in test_security.py wird vom unveraenderten tests/run.sh mitgenommen.
- Board-/Architect-Tools waren nicht verfuegbar; keine wesentliche fachliche Rueckfrage offen.

## Geaenderte/neue Dateien (gesamter Auftrag)

- `minecraft-java/rootfs/usr/local/lib/ha-minecraft/plugin_browser.py`
- `minecraft-java/rootfs/usr/local/lib/ha-minecraft/plugin_browser_jar.py` (neu)
- `minecraft-java/README.md` (nur Rechtepassage)
- `tests/test_security.py`
- `docs/arbeitsstand/ord-hassos-fix-a-1.md`
- `docs/fixes/fix-a.md` (neu)

Keine Aenderung an CHANGELOG, config.yaml oder den weiteren ausgeschlossenen Dateien. Keine Git-Schreibaktion, Installation oder manuelle Testrestbereinigung.

## Vorschlaege fuer Releasepflege (nicht umgesetzt)

- CHANGELOG: Plugin-/Mod-JAR-Aenderungen im Ingress-Browser sind serverseitig adminpflichtig; unberechtigte Anfragen erhalten HTTP 403. JAR-Helfer kompatibel in eigenes Modul ausgelagert.
- config.yaml: Keine neue Option oder Schemaaenderung erforderlich; Versionsanhebung ausschliesslich im regulaeren Releaseprozess festlegen.

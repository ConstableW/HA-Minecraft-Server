# Plugin-Quellen: Fehlerbehebung 0.8.1

Stand: 29.11.2026. Geprüft in der bereitgestellten Worker-Kopie. HTTP-Belege stammen von echten Requests dieser Windows-Maschine; automatisierte Tests verwenden ausschließlich gefälschte Netzantworten.

## Belegte Ursachen

Die Plugins-Tabelle wird in `plugin_browser.py` gerendert; die Abfrage und die installierte Version kommen aus `plugin_pins.py`. `plugin_pins.json` enthält die eingebauten Pins. Für diese Tabelle werden **GeyserMC v2 und Modrinth HYKaKraK**, weder GitHub-Releases noch Hangar, abgefragt.

| Abfrage | HTTP | Relevantes Ergebnis |
| --- | --- | --- |
| https://download.geysermc.org/v2/projects/geyser/versions | 404 | Bisher verwendeter, falscher Endpunkt |
| https://download.geysermc.org/v2/projects/floodgate/versions | 404 | Ebenfalls falscher Endpunkt, separat direkt geprüft |
| https://download.geysermc.org/v2/projects/geyser | 200 | `project_id: geyser`, `versions: ["2.1.0", …, "2.12.1"]` |
| https://download.geysermc.org/v2/projects/floodgate | 200 | `project_id: floodgate`, `versions: ["2.2.2", "2.2.3", "2.2.4", "2.2.5"]` |
| https://download.geysermc.org/v2/projects/geyser/versions/2.12.1/builds | 200 | `builds` enthält Objekte, höchster Build 1314; `downloads.spigot.sha256` vorhanden |
| https://download.geysermc.org/v2/projects/floodgate/versions/2.2.5/builds | 200 | Höchster Build 141, `downloads.spigot.sha256` entspricht Pin |
| https://download.geysermc.org/v2/projects/geyser/versions/latest/builds/latest | 200 nach Redirect | Konkretes Ziel `/v2/projects/geyser/versions/2.12.1/builds/1314` |
| https://download.geysermc.org/v2/projects/floodgate/versions/latest/builds/latest | 200 nach Redirect | Konkretes Ziel `/v2/projects/floodgate/versions/2.2.5/builds/141` |
| https://api.modrinth.com/v2/project/HYKaKraK/version?loaders=%5B%22bukkit%22%2C+%22paper%22%2C+%22spigot%22%5D | 200 | Release `m78nFxYg`, `version_number: 2.14.0+spigot`, `version_type: release`, Loader bukkit/folia/paper/purpur/spigot |

**Geyser/Floodgate:** Die Versionsliste liegt direkt am Projekt-Endpunkt, nicht unter `/versions`. Die bisherigen Tests simulierten irrtümlich den falschen Endpunkt als erfolgreich. `HTTPError` ist ein `OSError` und wurde pauschal als „Quelle nicht erreichbar“ dargestellt. Zusätzlich wurde derselbe HTTP-Fehler auf das Schwesterprojekt übertragen, ohne dessen URL abzufragen. Build-Liste und deren SHA256-Feld waren bereits korrekt ausgewertet; ein Parsefehler war hier nicht die Ursache.

**PacketEvents:** Der numerische Vergleich war bereits vorhanden. Der Parser verwarf jedoch stabile Releases mit dem Plattform-Zusatz `+spigot`. Dieselbe echte Modrinth-Antwort ergab mit dem alten Parser reproduzierbar **2.10.1**, mit dem neuen **2.14.0**. Die Datei heißt `packetevents-spigot-2.14.0.jar`; URL und SHA512 entsprechen dem unveränderten Pin (Hash beginnt `18a942cb55f64783`). Der Suffix bezeichnet hier die Plattform, keinen Prerelease.

**Floodgate installiert:** Die echte [gepinnt heruntergeladene JAR](https://download.geysermc.org/v2/projects/floodgate/versions/2.2.5/builds/141/downloads/spigot) hat SHA256 `21570aff9ce17d6983928e8552777760e1ede5050026b04c686b0ae112e6fd7e`. Ihr `plugin.yml` enthält `version: 2.2.5-SNAPSHOT (b141-81b65cc)`. Der bisherige reguläre Ausdruck erlaubte den Klammerzusatz nicht; Ergebnis `None`, bei diesem versionslosen Dateinamen schließlich „unbekannt“. Das reale Manifest enthält keine Implementation-Version. Download und Rohantworten wurden nur unter `.hasec-tmp/` abgelegt.

## Änderungen und Entscheidungen

- GeyserMC-Projekt-Endpunkt korrigiert, Projektkennung und Listenstruktur geprüft. Versionsliste und Builds werden numerisch absteigend ausgewertet; Download-Hashes kommen weiterhin aus der API.
- PacketEvents akzeptiert reine Versionsnummern, optional `v`, und den stabilen `+spigot`-Zusatz. `version_type=release`, Bukkit/Spigot/Paper-Loader, passender Spigot-JAR-Dateiname, erlaubte URL, konsistente Version/Release-ID und SHA512 bleiben erforderlich. Beta, RC, SNAPSHOT, Velocity/Fabric sowie Sources-JARs werden ausgeschlossen. Sortierung erfolgt vor Begrenzung auf 30 Versionen.
- Falls eine Quelle tatsächlich nur Versionen unterhalb des eingebauten PacketEvents-Pins liefert, erscheint **„Versionsliste älter als Pin“**. Kein Downgrade-Angebot und kein Ersetzen des Quellenergebnisses durch einen angeblich gefundenen Pin. Die belegte Ursache wird durch die korrekte Suffix-Auswertung behoben; die zusätzliche Prüfung erkennt künftige unvollständige Listen.
- JAR-Lesereihenfolge: `paper-plugin.yml`, `plugin.yml`, `META-INF/MANIFEST.MF` (`Implementation-Version`, einschließlich Zeilenfortsetzung), zuletzt vorhandene Dateinamen-Erkennung. Fehlerhafte einzelne Deskriptoren verhindern den nächsten Fallback nicht; jeweils maximal 512 KiB. Der volle Versionswert bleibt für die Anzeige erhalten, nur der Vergleich verwendet die numerische Basis.
- Eigene Meldungen: **DNS-Auflösung fehlgeschlagen**, **Zeitüberschreitung der Quelle**, **TLS-Verbindung fehlgeschlagen**, **Quelle: HTTP 404/500/...**, **Antwort nicht lesbar (Parsefehler)**. Sonstige Netzfehler behalten „Quelle nicht erreichbar“, strukturell unbrauchbare Antworten den bisherigen separaten Antwort-/Prüfwertfehler. HTTP-Fehler betreffen nur ihren Endpunkt; gemeinsame Netzfehler werden weiterhin pro Quelle zusammengefasst.
- Ein Prüfdurchlauf schreibt weiterhin genau eine kurze zusammengefasste Logzeile, ohne Traceback oder Antwortkörper. Keine zusätzliche Schleife oder häufigere planmäßige Abfrage.
- Cache-Schema 2 verwirft die falsch ermittelten alten Ergebnisse. Bei täglicher/wöchentlicher Prüfung wird einmal neu abgefragt, bei deaktivierter Prüfung erst über „Jetzt prüfen“.
- User-Agent bleibt `HA-Minecraft`, Accept `application/json`, API-Timeout 10 Sekunden pro Netzoperation, Download-Timeout 30 Sekunden. JSON-Limit 2 MiB. Redirects bleiben auf erlaubte HTTPS-Hosts begrenzt; Standard-Zertifikatsprüfung bleibt aktiv. Die korrigierten API-Endpunkte lieferten ohne Redirect HTTP 200. Kein Hinweis auf ein Header-, TLS- oder Timeoutproblem auf dieser Maschine.
- Version `0.8.1` in config.yaml und CHANGELOG. Eingebaute Pins, UI-Layout und `plugin_browser.py` unverändert. Geyser Build 1314 ist ein neuer Build derselben Version 2.12.1; der eingebaute Build 1313 wurde durch diesen Fix nicht automatisch angehoben.

## Prüfung und erwartete Anzeige

Gezielter Befehl (Windows, TEMP/TMP innerhalb `.hasec-tmp/`, `HA_TEST_BASH` auf Git-Bash):

```text
python -m unittest discover -s tests -p 'test_plugin_*.py'
```

**111 Tests grün:** 24 Pin-/Installationsprüfungen, 71 bestehende Tabellen-/Override-/Updateprüfungen, 16 neue Quellen-/JAR-Regressionstests mit weiteren Subtests. Die neuen Tests sperren echten Netzzugriff. Getestet sind echte Antwortformen, DNS, direkter/verpackter Timeout, TLS, HTTP 404/500, defektes JSON/UTF-8, getrennte Schwesterprojekt-Abfragen, Logbegrenzung, Versionssortierung/Plattform/Prereleases, alte Caches sowie generierte Test-JARs mit SNAPSHOT-, Manifest- und Dateinamen-Fallback.

Separate Live-Nachprüfung mit dem korrigierten `check_source()` erfolgreich: Geyser **2.12.1 / Build 1314**, Floodgate **2.2.5 / Build 141**, PacketEvents **2.14.0 / m78nFxYg**, sämtliche fünf API-Requests HTTP 200. Neues `jar_version()` erkennt die echte, hashgeprüfte Floodgate-JAR vollständig.

Nach Übernahme, Add-on-Neustart und erfolgreicher Prüfung erwartet die Plugins-Tabelle unter „Neueste gefunden“ **2.12.1 / 2.2.5 / 2.14.0**. Floodgate installiert zeigt **2.2.5-SNAPSHOT (b141-81b65cc)** oder **2.2.5**, wenn bereits ein gültiger Installationsnachweis des Pins vorliegt. Ohne eigene Overrides/Installationsfehler steht der Status auf „aktuell“. Bei neueren Veröffentlichungen zeigt die Tabelle entsprechend neuere stabile Versionen.

HA-Container-Netz/DNS und Live-Ingress wurden hier nicht geprüft. Die drei gemeldeten Fehler sind bereits auf Windows erklärt; zusätzliche HA-Netzprobleme sind weder belegt noch ausgeschlossen. Falls die Quelle auf HA weiterhin fehlschlägt, **im Add-on-Container** diesen lesenden Diagnosebefehl ausführen (gleicher Parser, Header, Timeout und TLS wie im Produkt; kein Installieren):

```sh
PYTHONPATH=/usr/local/lib/ha-minecraft python3 - <<'PY'
import plugin_pins as p
def fetch(url):
    print('GET', url)
    return p.http_json(url)
for pid in p.ORDER:
    try:
        result = p.check_source(pid, fetch)
        print(pid, result['latest']['version'])
    except Exception as exc:
        print(pid, p._error_text(exc), type(exc).__name__, str(exc))
PY
```

## Übergabegrenze

Die bereitgestellte Kopie enthält kein `.git`. Keine Branch-/Commit-Aktion und kein Push. Externer Originalordner und UNC-Ziel wurden wegen der Worker-Kopie-Grenze nicht geöffnet oder geändert. Deshalb **kein Commit-Hash, kein Robocopy-Exitcode**. Lokale vorhandene Spiegeldateien unter `hasec-arbeitsordner/homeassist-folder/` werden identisch gehalten.

Laut Worker-Rahmen führt HASEC die vollständige Suite nach diesem Lauf selbst aus; `bash tests/run.sh` wurde hier nicht gestartet. Nach Übernahme verbleiben der vollständige Self-Test, genau ein Themen-Commit auf dem bestehenden master mit bisheriger HASEC-Identität und der angeforderte PowerShell-Sync ohne Löschung. Dabei den Add-on-Unterordner `minecraft-java` als Paketwurzel beachten; der Repository-Root enthält zusätzlich Tests und Dokumentation.

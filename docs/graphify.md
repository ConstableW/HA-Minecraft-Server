# Graphify-Graph aktualisieren

`graphify-out/` enthält dauerhaft den Code-Graphen des Minecraft-Server-Addons zur Navigation und Strukturanalyse.

Unter Windows mit installiertem `uv`/`uvx` aus der Projektwurzel aufrufen:

```cmd
tools\graphify-update.cmd
```

Das Skript wechselt selbst in die Projektwurzel, verwendet **graphifyy==0.9.121** und beendet sich bei Fehlern mit dem jeweiligen Exitcode. Es führt aus:

```cmd
uvx --from graphifyy==0.9.121 graphify extract . --code-only --no-cluster --exclude .hasec-tmp/ --exclude .hasec-cli-codex/ --exclude tmp_vr1o119/
uvx --from graphifyy==0.9.121 graphify cluster-only --no-label
```

Die Ausschlüsse halten Worker-Werkzeuge und den geschützten Ordner `tmp_vr1o119/` aus dem Graphen. Ignore-Dateien bleiben unverändert. Die Analyse läuft lokal **ohne LLM**, ohne API-Schlüssel und mit **0 LLM-Tokens**. Netz ist bei vorhandenem Python nur für den PyPI-Download von Graphify und seinen Abhängigkeiten nötig; vollständig gecachte Pakete können mit `UV_OFFLINE=1` verwendet werden. Muss uv erst Python bereitstellen, benötigt auch dieser Download Netz.

uv verwendet `<Temp>\hassos-uv\cache`, `\tools` und `\python` über `UV_CACHE_DIR`, `UV_TOOL_DIR` und `UV_PYTHON_INSTALL_DIR`. Die uv-Caches dürfen nie im Projekt landen. Deshalb nimmt das Skript `%TEMP%` nur, wenn der Ordner außerhalb der Projektwurzel liegt. Sonst weicht es auf `%LOCALAPPDATA%\Temp` aus, und liegt auch der im Projekt, bricht es mit Exitcode 2 und einer Fehlermeldung ab. `tools\graphify-update.cmd --check-temp` zeigt nur den gewählten Ordner an und startet Graphify nicht (am 27.11.2026 geprüft: TEMP außerhalb, TEMP im Projekt, beide im Projekt). Es entsteht keine Projekt-`.venv`.

## Versionierung

Versioniert werden nur `graphify-out/graph.json` und `graphify-out/GRAPH_REPORT.md`. `graph.html`, `manifest.json`, die `.graphify_*`-Dateien und `cache/` sind erzeugte Neben- und Cachedateien, enthalten teils lokale absolute Pfade und gehören nicht ins Repository. Die uv-Caches liegen ohnehin außerhalb des Projekts.

Ausgabe in `graphify-out/`:
- `graph.json`: maschinenlesbarer Graph.
- `GRAPH_REPORT.md`: Kennzahlen, Communities und Verbindungen.
- `graph.html`: interaktive Ansicht; beim Öffnen lädt sie `vis-network` von `unpkg.com` und benötigt dafür zusätzlich Netz.
- `manifest.json`, versteckte `.graphify_*`-Dateien und `cache/`: von Graphify erzeugte Analyse- und Aktualisierungsdaten (keine uv-Caches). Einige enthalten lokale absolute Pfade; nach einem Umzug den oben gezeigten Extraktionsbefehl einmal mit zusätzlichem `--force` und danach den Clustering-Befehl ausführen. Ein normaler inkrementeller Lauf aktualisiert den Wurzelpfad bei unveränderten Quellen nicht.

Lauf vom 27.11.2026: 1.180 Knoten, Extraktion 2.893 Kanten, Abschlussbericht 2.885 Kanten, 35 Communities. Die finale `graph.json` enthält 2.893 Link-Einträge; diese Abweichung zum Bericht wurde festgestellt, ihre Ursache nicht untersucht. HTML wurde erzeugt, die Browserdarstellung nicht geprüft.

Laut Owner-Nachtrag vom 26.11.2026 dürfen `graph.json` und `GRAPH_REPORT.md` versioniert werden. Die tatsächliche Übernahme führt HASEC durch. Im Projekt-Repository ergab `git check-ignore -v graphify-out/graph.json graphify-out/GRAPH_REPORT.md` am 27.11.2026 keinen Treffer (Exit 1). Beide Dateien werden also nicht ignoriert, und es wurde keine `.gitignore` angelegt. Weil auch die Nebendateien nicht ignoriert werden, beim Versionieren nur die zwei Dateien gezielt hinzufügen (kein `git add -A` auf `graphify-out/`). Vollständige Befehls-, Prüf- und Dateiliste: [Arbeitsstand](arbeitsstand/ord-hassos-graphify-out-1.md).

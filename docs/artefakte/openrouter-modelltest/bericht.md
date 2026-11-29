# OpenRouter-Modelltest: Code-Review Log-Flut (Stand 29.11.2026)

Rein lesender Vergleich. Alle Modelle bekamen denselben Auftrag (Profil cli_read/1, API-Worker über OpenRouter, Abrechnung free_tier, Anbieter dürfen auf Eingaben trainieren). Sie durften nur diese vier Dateien lesen:
`minecraft-java/rootfs/usr/local/lib/ha-minecraft/rcon_client.py`, `.../console_filter.py`, `docs/fixes/log-flut.md`, `tests/test_log_flut.py`.
Die Review-Fragen waren: (1) RCON-Verbindungslogik, (2) verschluckte Fehler im Konsolenfilter, (3) fehlende Tests, (4) Doku gegen Code. Das Format war eine Zeile je Befund mit Datei:Zeile.

Jeden Befund habe ich am Code geprüft (Stand master@20e0cfb plus ungecommittete Log-Flut-Arbeit). Die Bewertung:
**richtig** = trifft zu und ist relevant · **richtig/irrelevant** = stimmt, ist aber Absicht oder ohne praktische Wirkung · **teils** = Kern stimmt, Darstellung übertrieben · **falsch** = widerspricht dem Code oder dem Protokoll · **halluziniert** = stützt sich auf Code, den das Modell nicht hatte, oder auf Text, den es nicht gibt.

## Übersicht

| Modell | Lauf | Dauer | Tokens ein/aus | Kosten | Befunde | richtig | richtig/irrel. | teils | falsch/halluz. | Zeilennummern |
|---|---|---|---|---|---|---|---|---|---|---|
| nvidia/nemotron-3-ultra-550b-a55b:free | fertig | 5:19 min | 62 133 / 6 248 | 0 (free) | 16 | 5 | 4 | 3 | 4 | gemischt (z. B. `_read` Z. 54 genau, andere um 15–30 daneben) |
| nvidia/nemotron-3.5-super-vl:free | fertig | 2:49 min | 47 362 / – | 0 (free) | 16 | 6 | 2 | 3 | 5 | meist um ca. 4 Zeilen verschoben, console_filter fast genau |
| nvidia/nemotron-3.5-lightning:free (Lauf 1) | fertig | 3:58 min | 62 512 / 18 269 | 0 (free) | 8 | 0 | 5 | 0 | 3 | fast alle falsch (z. B. Z. 14 statt 49) |
| nvidia/nemotron-3.5-lightning:free (Lauf 2, Auto-Ersatz für Gemma 26B) | fertig | 2:19 min | – | 0 (free) | 10 | 1 | 1 | 0 | 8 | unbrauchbar (u. a. „36-34“) |
| google/gemma-4-31b-it:free | **gescheitert** | – | – | – | – | – | – | – | – | – |
| google/gemma-4-26b-a4b-it:free | **gescheitert** | – | – | – | – | – | – | – | – | – |

**Gemma 4 31B** scheiterte am Kontingentende: `quota_exhausted` mit HTTP 429 von OpenRouter, Free-Tier. HASEC startete daraufhin von sich aus einen Ersatzlauf mit claude-code/haiku. Den habe ich abgebrochen, weil er für einen OpenRouter-Vergleich nichts aussagt.
**Gemma 4 26B A4B** scheiterte ebenfalls an `quota_exhausted` (HTTP 429). HASEC setzte automatisch Nemotron 3.5 Lightning als Ersatz ein. Ich hatte diesen Lauf pausiert, er wurde trotzdem fertig. Er dient hier als zweiter Lightning-Lauf und zeigt die Streuung desselben Modells.
**Google Gemini 3.7 Flash** (im Vorschlag der Leitung) wurde nicht gestartet, weil das Free-Kontingent der Google-Modelle schon bei Gemma erschöpft war.
Kosten: alle Läufe kosteten 0 (free_tier, HASEC-Schätzung „api_money 0“).
Besonderheiten: Kein Modell hat etwas geschrieben. Alle Läufe blieben ohne Quarantäne und Formatabbruch. Lightning Lauf 1 hängte ungefragt einen `hasec-erfahrung`-Block mit Tippfehlern an („IGNOREASE“). Lightning Lauf 2 schrieb Überschriften statt des verlangten Zeilenformats.

## Bewertung je Modell

### Nemotron 3 Ultra (550B): 16 Befunde
- F1 Mehrpaket-Antworten gehen verloren (`command()` gibt nach dem ersten Paket mit passender ID zurück). **richtig**, der wichtigste Modellbefund. Die Restpakete werden beim nächsten Befehl als fremde ID übersprungen. Es gibt also keinen Versatz, aber die Ausgabe wird abgeschnitten (Minecraft teilt bei ca. 4096 Byte).
- F2 Antworten über 8192 Byte und negative Länge: **falsch**. Minecraft sendet höchstens ca. 4 KiB je Paket, und eine negative Länge fängt schon `size < 10` ab.
- F3 Kein Wiederholversuch beim ersten Verbindungsaufbau: **richtig/irrelevant**, das ist laut Docstring Absicht.
- F4 Überlauf der Request-ID: **richtig/irrelevant** (Lock serialisiert).
- F5 `]: Saved the game` filtert auch „…Saved the game configuration“: **falsch**, das Muster ist mit `\s*$` verankert.
- F6 Erstes NOISE-Muster ohne IGNORECASE: **richtig/irrelevant**, es kann nur zu wenig filtern, nie Fehler verschlucken.
- F7 `Exception` ohne Wortgrenze: **richtig/irrelevant**, das ist die sichere Richtung.
- F8 Kein Test für Mehrpaket-Antworten: **richtig**.
- F9 Kein Test für Länge >8192 bzw. negativ: **teils**.
- F10 Kein Test für Timeout und close während eines Befehls: **richtig**.
- F11 Kein Test für Stacktrace-Block und Groß-/Kleinschreibung: **teils**, einzelne Stacktrace-Zeilen sind getestet.
- F12 Kein Test für kaputte Snapshot-Datei und Schreibrechte: **richtig** (gering).
- F13 Doku nennt „Saved the game“ breiter als der Code: **teils** (Kurzschreibweise in der Doku).
- F14 Doku nennt nicht alle Schutzwörter (WARNING, Traceback, `at …(`): **richtig** (gering).
- F15 Test prüft nur den String des Intervalls: **falsch** als Doku-Abweichung (kein Widerspruch).
- F16 Doku täusche einen Python-Default vor: **falsch**, die Doku nennt config.yaml.

### Nemotron 3.5 Super VL: 16 Befunde
- F1/F14 `close()` hält den Lock nicht, die Doku sagt „thread-sicher“: **richtig** (gering, heute ruft niemand `close()` parallel auf).
- F2 Auth-Schleife bricht bei `kind == COMMAND` ab: **falsch**. Die Auth-Antwort hat im RCON-Protokoll Typ 2 (= COMMAND), das ist also korrekt.
- F3 `data[8:-2]` setzt 2 Null-Bytes voraus: **falsch**, das Protokoll schreibt sie vor.
- F4 `size < 10` lasse zu kleine Pakete durch (Minimum 14): **falsch**. Das Längenfeld zählt sich nicht mit, 10 ist das Minimum.
- F5 Kein Wiederholversuch beim ersten Verbindungsaufbau: **richtig/irrelevant** (Absicht).
- F6/F15 `]: Saved the game` breiter als in der Doku beschrieben: **teils**, es trifft nur INFO-Zeilen ohne Fehlerwort.
- F7 Stacktrace-Zeilen könnten zufällig auf NOISE passen: **falsch**, ohne konkreten Fall und praktisch ausgeschlossen.
- F8 Kein Test für `close()` parallel zu `command()`: **richtig**.
- F9 Kein Test für ungültige Länge und abgebrochene Reads: **richtig**.
- F10 Kein Test für `settings_from_env` mit ungültigem Port: **richtig** (gering).
- F11 Kein Test für eine Zeile, die NOISE und NEVER_FILTER zugleich trifft: **falsch**, den gibt es („Caused by: Rcon issued server command: /list“).
- F12 Kein Test für ungültiges CLI-Argument: **richtig/irrelevant**.
- F13 Kein Test für einen zusammenhängenden Stacktrace-Block: **teils**.
- F16 Doku unterscheidet Exit 1 und 3 nicht: **falsch**, die Doku sagt „1 Abbruch nach dem ersten Befehl, 3 nichts gesendet“.
- Übersehen: Mehrpaket-Antworten.

### Nemotron 3.5 Lightning: Lauf 1 mit 8 Befunden
- F1 Überlauf der Request-ID: richtig/irrelevant. F2 „nur zwei Versuche ohne Backoff“: richtig/irrelevant, falsch beschrieben (der zweite Versuch gilt nur für wiederverwendete Verbindungen). F3 Grenze 8192 als „hoch“: **falsch**. F4 Groß-/Kleinschreibung: richtig/irrelevant. F5 Zeilen mit Zusatztext bleiben stehen: richtig/irrelevant (sichere Richtung). F6 Keine Tests mit leeren Zeilen: richtig/irrelevant, aber falsche Datei angegeben (console_filter.py statt tests). F7 CLI-Argument: richtig/irrelevant. F8 Exit-Codes in der Doku: **falsch**.
- Kein einziger relevanter Befund. Mehrpaket-Antworten und das doppelte Senden übersehen.

### Nemotron 3.5 Lightning: Lauf 2 (Ersatz für Gemma 26B) mit 10 Befunden
- F2 „Socket-Zustand nach Doppelfehler unklar“: **falsch** (`close()` setzt None, der nächste Aufruf verbindet neu). F5 „hoch“: Muster treffe „Rcon failed: /list timeout“: **falsch**, das Muster verlangt „Rcon issued server command:“. F7 „Errors“ im Plural: **falsch** in der Wirkung, NEVER_FILTER greift nur, wenn NOISE schon passt. F9/F10 Challenge-Drossel bzw. Fallback „existiert nicht“: **halluziniert**, beides liegt in nicht übergebenen Dateien (bin/ha-minecraft, challenge_machine.py). F1, F3, F4 vage oder theoretisch: **falsch**. F6: richtig/irrelevant. F8 fehlende Tests für Framing und Timeouts: **richtig** (pauschal).
- Gleiches Modell, gleicher Auftrag, deutlich andere und schlechtere Befunde: große Streuung.

## Selbst am Code bestätigte echte Befunde

1. **Doppeltes Senden nach Zeitüberschreitung** (`rcon_client.py`, `command()`, Ausnahmezweig `except (OSError, struct.error)` ca. Z. 109–113): Tritt auf einer wiederverwendeten Verbindung nach `_send` ein `socket.timeout` beim Lesen auf, schließt der Client die Verbindung, verbindet neu und schickt den Befehl **ein zweites Mal**. Nicht idempotente Befehle (`give`, `tellraw`, Belohnungen) können dann doppelt laufen. Mittel. **Hat kein Modell gefunden.**
2. **Exit 3 „nothing was sent“ stimmt nicht immer** (`rcon_client.py`, `main()`, Kommentar bei `return 3`): Scheitert der erste Befehl auf einer frischen Verbindung erst nach dem Senden (Timeout beim Lesen), gilt er trotzdem als „nichts gesendet“. `challenge_bridge_loop` schickt dann alle Zeilen per `rcon_cmd` noch einmal, und auch hier wird doppelt gesendet. `RconError` selbst sagt korrekt „nothing or unknown amount was sent“. Gering bis mittel. **Kein Modell.**
3. **Mehrpaket-Antworten werden abgeschnitten** (`command()`, ca. Z. 99–102): nur das erste Paket wird zurückgegeben, die übrigen beim nächsten Befehl verworfen. Bei `list` mit vielen Spielern oder langen Plugin-Ausgaben fehlt Text. Mittel. **Gefunden von: Nemotron 3 Ultra.**
4. **`close()` ohne Lock** (ca. Z. 82–88), obwohl der Docstring und die Doku „thread-sicher“ sagen. Heute gibt es keinen parallelen Aufrufer, daher gering. **Gefunden von: Super VL.**
5. **Testlücken**: Mehrpaket-Antwort, Timeout nach dem Senden (doppeltes Senden), close während eines Befehls, ungültige Paketlänge bzw. abgebrochener Read, kaputte Snapshot-Datei. **Teilweise gefunden von Ultra und Super VL.**
6. **Doku unvollständig**: Die Liste der nie gefilterten Wörter in log-flut.md lässt WARNING, Traceback und `at …(`-Zeilen aus. Gering. **Gefunden von: Ultra.**

Zur Prüffrage (2): Einen Fall, in dem der Konsolenfilter eine echte Fehler- oder Warnmeldung verschluckt, habe ich nicht gefunden. Alle NOISE-Muster sind am Zeilenende verankert, und NEVER_FILTER wird vorher geprüft. Die gemeldeten „verschluckt“-Befunde der Modelle (Ultra F5, Lightning-2 F5) sind falsch.

## Empfehlung

- **Nemotron 3 Ultra**: als **kostenloser Zweitprüfer** brauchbar, mit Nachprüfung. Es hat als einziges Modell einen echten Protokollfehler (Mehrpaket-Antworten) gefunden, liefert aber rund ein Viertel Fehlbefunde. Nicht als alleiniger Prüfer und nicht für kritische Abnahmen.
- **Nemotron 3.5 Super VL**: schnell (unter 3 min) und gut für **Testlücken-Listen und Routine-Reviews**. Bei Protokolldetails liegt es oft daneben (3 Falschaussagen zu RCON), die zentralen Fehler hat es übersehen.
- **Nemotron 3.5 Lightning**: **nicht für Reviews** geeignet. Fehlbefunde und Halluzinationen, falsche Zeilen, große Streuung zwischen zwei Läufen. Höchstens für einfache Zusammenfassungen.
- **Gemma 4 (31B/26B)** und **Gemini 3.7 Flash**: nicht bewertbar, weil das Free-Kontingent erschöpft war (429). Ein neuer Versuch lohnt sich nur bei freiem Kontingent.
- Allgemein: Kein Free-Modell hat den wichtigsten Fehler (doppeltes Senden nach Timeout) gefunden. Für Abnahmen bleiben Codex/Claude der Maßstab. Free-Modelle taugen höchstens als zusätzliche Augen, ihre Befunde müssen immer nachgeprüft werden.

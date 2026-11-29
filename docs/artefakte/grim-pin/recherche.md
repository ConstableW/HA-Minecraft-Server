# Grim-Pin – Recherche (Stand 29.11.2026)

Rein lesende Recherche für `VERIFIED_GRIM_BUILD` in
`minecraft-java/rootfs/usr/local/lib/ha-minecraft/security.py`. Kein Code geändert, keine JAR im Projekt.

**Quellenlage:** Zwei unabhängige Worker-Läufe haben die JAR geladen und selbst gehasht (Lauf `ord-hassos-grim-pin-recherche`, Sonnet; Lauf `grim-pin-jar-hash`, Haiku, nur Temp-Ordner, danach gelöscht). Modrinth-Version und README hat der Architect am 29.11. zusätzlich direkt abgerufen.

## Was der Code verlangt (gelesen in security.py)

- `prepare_grim()` lädt automatisch nur, wenn Katalog-`version_number` == Pin-`version`, Katalog-`sha512` == Pin-`sha512` **und** `server_minecraft_version()` in Pin-`minecraft_versions` steht.
- `server_minecraft_version()`: Option `minecraft_version`, bei `LATEST` (Standard in `config.yaml`) die Zeile `Starting minecraft server version X` bzw. `Loading Purpur … for Minecraft X` aus `logs/latest.log`. Ohne Log → leer → kein Auto-Download (sicheres Scheitern).
- `grim_initial_config()` sucht im JAR die Ressource `punishments.yml` (Wurzel `Punishments`).
- `data_paths()` erwartet die Laufzeitdatei unter `plugins/GrimAC/punishments.yml`.

## 1. Version und Download – belegt

Quelle: https://api.modrinth.com/v2/version/baDrVvfo (vom Architect am 29.11.2026 direkt abgerufen), Liste: https://api.modrinth.com/v2/project/grimac/version

| Feld | Wert |
|---|---|
| Name | Grim Anticheat (Bukkit) 2.3.74 |
| `version_number` | `2.3.74` (ohne Präfix/Suffix, exakter Vergleich passt) |
| `version_type` | `release`, veröffentlicht 2026-10-21T05:32:25Z |
| loaders | bukkit, folia, paper, purpur, spigot |
| Datei (primary) | `grimac-bukkit-2.3.74.jar`, 13 190 550 Byte |
| URL | https://cdn.modrinth.com/data/LJNGWSvH/versions/baDrVvfo/grimac-bukkit-2.3.74.jar |
| sha512 (API) | `3ac8793dccccc05b6ed671cdaea0fdc3309240ceb9fd6d6dee1c35a6aa8ea58be95e0e929278e56a604a6ce3dd1db4ac882510d473b09a91e9635fdb934b424a` |
| sha1 (API) | `54ef0d8608c1dfd4afd87f5ee6f52656c661879d` |
| game_versions | 1.7.2–1.7.10, 1.8–1.21.11, 26.1, 26.1.1, 26.1.2, 26.2, 26.3 (84 Einträge) |

- Neuere Einträge `2.3.75-<commit>` sind laut Worker-Lauf 1 alle `alpha` (Stand 25.11.2026). 2.3.74 ist damit die neueste stabile Version. *(Worker-Angabe aus der Versionsliste, vom Architect nicht einzeln nachgeprüft.)*
- GitHub-Release v2.3.74 (https://github.com/GrimAnticheat/Grim/releases/tag/v2.3.74): laut Worker-Lauf 1 **ohne Assets und ohne Prüfsummen**; Tag-Commit `f31ba92…` passt zu `git.commit=f31ba92` in `grimac.properties` der JAR.
- Hangar (https://hangar.papermc.io/GrimAnticheat/GrimAnticheat): laut Worker-Lauf 1 nur 2.3.72 mit externem Link; in der README durchgestrichen. Als Quelle ungeeignet.

## 2. Hash – selbst gerechnet, zweifach

| Prüfung | Lauf 1 | Lauf 2 | API |
|---|---|---|---|
| Größe | 13 190 550 | 13 190 550 | 13 190 550 |
| SHA-512 | `3ac8793d…934b424a` | `3ac8793d…934b424a` | gleich |
| SHA-1 | `54ef0d86…661879d` | `54ef0d86…661879d` | gleich |
| SHA-256 (nur Lauf 1) | `3ac71c0b6ef8ab586c1dd3ab4c0b3254394ef39d048e4985efb2898b9fef628c` | – | nicht angeboten |

Einschränkung: Der Hash belegt, dass die Datei der Modrinth-Angabe entspricht (Transportintegrität). Eine zweite, unabhängige Hash-Quelle (GitHub-Prüfsumme, Signatur des Herausgebers) gibt es nicht.

## 3. JAR-Inhalt – belegt (selbst gelesen, beide Läufe übereinstimmend)

- Nur `plugin.yml`, **kein** `paper-plugin.yml`: `name: GrimAC`, `version: 2.3.74`, `main: ac.grim.grimac.platform.bukkit.GrimACBukkitLoaderPlugin`, `api-version: "1.13"`, `folia-supported: true`, Beschreibung „designed for 26.3 with 1.8–26.3 support“. softdepend u. a. ProtocolLib, ViaVersion, Geyser-Spigot, floodgate, LuckPerms.
- `plugin_service.identity()` / `is_grim_jar()` prüfen auf Namen `grimac` → passt (`GrimAC`, kleingeschrieben).
- Bytecode Java 17 (Klassen-Major 61, Lauf 1); PacketEvents eingebettet (`build.shade_pe=true`, `2.14.1+addb80e-SNAPSHOT`).
- **Keine Ressource `punishments.yml` im JAR-Wurzelverzeichnis.** Stattdessen `punishments/{de,en,es,fr,it,ja,nl,pt,ru,tr,zh}.yml` sowie `config/<sprache>.yml`.
- Format `punishments/en.yml` (wörtlich, Auszug):

```yaml
Punishments:
  Simulation:
    remove-violations-after: 300
    checks:
      - "Simulation"
      - "GroundSpoof"
      - "Timer"
      - "TimerLimit"
      - "NoFall"
    # Threshold:Interval Command  (M > 0: bei N, N+M, …; M = 0: einmal bei N)
    commands:
      - "100:40 [alert]"
      - "1:1 [log]"
      - "100:100 [webhook]"
      - "100:100 [proxy]"
```

  Sonderbefehle: `[alert]`, `[log]`, `[webhook]`, `[proxy]`; Platzhalter `%player%`, `%check_name%`, `%vl%`, `%verbose%`. **`[setback]` kommt in der Vorlage nicht vor; kein kick/ban** (nur als Kommentarbeispiel). Struktur (Wurzel `Punishments`, `checks`, `commands` als `N:M aktion`, `remove-violations-after`) entspricht der Annahme in `validate_punishments_document()`.

## 4. Minecraft-/Plattformversionen

Belegt:
- Modrinth `game_versions` siehe Abschnitt 1.
- README (https://raw.githubusercontent.com/GrimAnticheat/Grim/2.0/README.md, vom Architect abgerufen): „It currently supports Minecraft versions 1.8–26.3“, „Java 17 or higher“, „A Spigot, Paper, Folia, or Fabric server environment“, Branch 2.0 „feature-complete“.
- Abweichung: Der Modrinth-Projekttext (https://modrinth.com/plugin/grimac) nennt laut Lauf 1 noch „1.8-1.21“; Modrinth listet zusätzlich 1.7.x, die README nicht.

Nicht belegt:
- Dass 2.3.74 auf einem konkreten Paper-/Purpur-Build (insbesondere 26.x) tatsächlich lädt. Katalogangabe ist kein Livetest.
- Paper-Mindestbuild (`api-version 1.13` ist nur die Bukkit-Mindest-API).
- Die Logzeilen, die `parse_grim_runtime_status()` erwartet (`Enabling GrimAC v…`, `Registering tick schedulers`): kein Serverlauf.
- Ob Grim 2.3.74 zur Laufzeit `plugins/GrimAC/punishments.yml` anlegt (aus `punishments/<sprache>.yml`) oder einen anderen Dateinamen nutzt. Davon hängt der Ingress-Editor (`data_paths()["punishments"]`) ab.

## 5. Geyser / Bedrock

Belegt (README, s. o.): „Geyser players are fully exempt from the anticheat to prevent false positives.“ und „If you use Geyser, Floodgate must be installed on the backend server (where Grim is) so Grim can access the Floodgate API.“
JAR (Lauf 1): `ac/grim/grimac/utils/reflection/GeyserUtil` verweist auf `org.geysermc.floodgate.api.FloodgateApi` / `isFloodgatePlayer`; `Geyser-Spigot` und `floodgate` stehen nur als softdepend.
Nicht belegt: Verhalten ohne Floodgate auf dem Backend (vermutlich keine Ausnahme → Fehlalarme). Die Projektregel „Bedrock nie anhand von Grim-VL sanktionieren“ bleibt deshalb nötig.

## 6. Folgen für den Code (Entscheidung Architect, nicht Teil dieser Recherche)

1. `grim_initial_config()` findet mit 2.3.74 **keine** `punishments.yml` und gibt `{}` zurück. Dann schreibt Grim seine eigene Vorlage: nur `[alert]`, `[log]`, `[webhook]`, `[proxy]`, **kein Kick**. Das ist sicher, aber die addon-eigene Alert-Schwelle greift nicht.
2. Würde man auf `punishments/en.yml` umstellen, entfernt der bestehende Filter („nur `[setback]` behalten“) alle Vorlagenbefehle einschließlich `[log]`. Vorher klären, ob die Grim-Ereignisauswertung des Addons auf `[log]`-Zeilen angewiesen ist.
3. Bei `minecraft_version: LATEST` kann das Basisimage künftig eine Version > 26.3 starten. Dann greift der Pin nicht und es gibt keinen Auto-Download. Das ist gewollt (sicheres Scheitern), muss aber in der Oberfläche verständlich gemeldet werden.

## Pin-Vorschlag

Ein Pin ist **möglich**: Version und SHA-512 sind in der Primärquelle belegt und zweimal unabhängig nachgerechnet.

```python
VERIFIED_GRIM_BUILD = {
    "version": "2.3.74",
    "sha512": "3ac8793dccccc05b6ed671cdaea0fdc3309240ceb9fd6d6dee1c35a6aa8ea58be95e0e929278e56a604a6ce3dd1db4ac882510d473b09a91e9635fdb934b424a",
    "minecraft_versions": ["1.21.11", "26.1", "26.1.1", "26.1.2", "26.2", "26.3"],
}
```

`minecraft_versions` ist bewusst eine Teilmenge der 84 Katalogeinträge: die aktuelle Linie, die Paper/Purpur heute ausliefern. Ältere Versionen nur aufnehmen, wenn der Owner sie wirklich betreibt.

Vorbehalte (vor dem Scharfschalten offen):
1. Kein Livelauf auf Paper/Purpur 26.x: Laden, Logzeilen und Laufzeit-Dateiname von `punishments.yml` sind unbelegt. Empfehlung: ein Probestart auf der echten HA-Instanz, bevor der Pin für die automatische Erstinstallation genutzt wird.
2. `grim_initial_config()` ist mit 2.3.74 wirkungslos (siehe Abschnitt 6). Unschädlich, aber eine bewusste Entscheidung.
3. Integrität nur gegen Modrinth; keine Herausgeber-Signatur.
4. Jeder neue Release braucht einen neuen Pin (Version und Hash) und eine neue Prüfung; laut `config/en.yml` (`config-flavor: V2`) lehnt ein künftiges Grim 3.x V2-Konfigurationen ab.

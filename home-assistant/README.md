# Home Assistant Dashboard Sensors

Legacy manual YAML helpers. Prefer the add-on MQTT Discovery exporter when you do not want YAML-based helpers.

## Install

1. If you use the add-on auto installer, start the add-on once and check that these files exist in `/config`.
2. If you install manually, copy `minecraft_addon_config_sensor.py` to `/config/minecraft_addon_config_sensor.py`.
2. Copy `minecraft_server_sensor.py` to `/config/minecraft_server_sensor.py`.
3. Copy `minecraft_package.yaml` to `/config/packages/minecraft_package.yaml`.
4. Make sure packages are enabled in `/config/configuration.yaml`:

```yaml
homeassistant:
  packages: !include_dir_named packages
```

5. Restart Home Assistant.
6. Open Developer Tools -> States and check:

```text
sensor.minecraft_addon_config
sensor.minecraft_server_status
binary_sensor.minecraft_server_online
sensor.minecraft_players_online
sensor.minecraft_latency
sensor.minecraft_backup_count
sensor.minecraft_active_world
sensor.minecraft_active_slot
```

7. Replace the Minecraft dashboard raw YAML with `dashboards/minecraft-dashboard.yaml`.

World switching is handled by the add-on MQTT Discovery exporter through `select.minecraft_java_server_minecraft_world`. The manual YAML package only exposes read-only helper sensors.

## Why this is needed

Lovelace dashboards cannot read Home Assistant add-on option files directly. The command line sensor reads the durable add-on YAML from `/media/minecraft-java/addon-options.yaml` first, then falls back to `/addon_configs/local_minecraft_java/options.yaml`, and exposes the values as normal Home Assistant entities.

`/addon_configs/local_minecraft_java/options.yaml` is still kept as a readable runtime copy, but `/media/minecraft-java/addon-options.yaml` is the reinstall-safe backup because it lives with the Minecraft data.

`minecraft_server_sensor.py` reads `/media/minecraft-java` for world, plugin, log, and backup counts. It also tries a Minecraft status ping to `127.0.0.1:25565`; when the server is running this fills player count, max players, latency, MOTD, and server version.

Useful generated entities:

- `binary_sensor.minecraft_server_online`
- `sensor.minecraft_players_online`
- `sensor.minecraft_players_max`
- `sensor.minecraft_latency`
- `sensor.minecraft_server_version`
- `sensor.minecraft_plugin_count`
- `sensor.minecraft_backup_count`
- `sensor.minecraft_backup_total`
- `sensor.minecraft_latest_backup`
- `sensor.minecraft_world_count`
- `sensor.minecraft_world_exists`

## Recorder schonen

`sensor.minecraft_server_status` enthält keine schnell wechselnden Attribute mehr (`latency_ms`, `host`, `port`, `protocol`, `motd`, `log_count`, `data_dir`, `config_path`, `latest_backup_path`, `latest_backup_mtime` sind entfallen). Die Latenz liefert `sensor.minecraft_latency` als eigener Sensor (`minecraft_server_sensor.py --latency`) in 10-ms-Stufen. Bestehende Automationen/Karten, die diese Attribute lesen, müssen angepasst werden. Wer die Historie nicht braucht:

```yaml
recorder:
  exclude:
    entities:
      - sensor.minecraft_server_status
      - sensor.minecraft_latency
    entity_globs:
      - sensor.minecraft_*_latency
```

# Graph Report - work  (2026-11-27)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 1180 nodes · 2885 edges · 35 communities (25 shown, 10 thin omitted)
- Extraction: 99% EXTRACTED · 1% INFERRED · 0% AMBIGUOUS · INFERRED: 21 edges (avg confidence: 0.8)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- Community 0
- Community 1
- Community 2
- Community 3
- Community 5
- Community 6
- Community 7
- Community 8
- Community 9
- Community 10
- Community 11
- Community 12
- Community 13
- Community 14
- Community 15
- Community 16
- Community 17
- Community 18
- Community 19
- Community 20
- Community 21
- Community 22
- Community 23
- Community 25
- Community 26
- Community 27
- Community 28
- Community 29
- Community 30
- Community 31
- Community 32
- Community 33
- Community 34

## God Nodes (most connected - your core abstractions)
1. `schema` - 102 edges
2. `options` - 82 edges
3. `SecurityTests` - 36 edges
4. `PluginBrowser` - 34 edges
5. `log()` - 23 edges
6. `base_options()` - 22 edges
7. `record_xray_observation()` - 21 edges
8. `BackupTests` - 21 edges
9. `cards` - 20 edges
10. `load_options()` - 20 edges

## Surprising Connections (you probably didn't know these)
- `run.sh script` --calls--> `create_backup()`  [EXTRACTED]
  tests/run.sh → minecraft-java/rootfs/usr/local/lib/ha-minecraft/backup.sh
- `run.sh script` --calls--> `memory_to_mib()`  [EXTRACTED]
  tests/run.sh → minecraft-java/rootfs/usr/local/lib/ha-minecraft/common.sh
- `run.sh script` --calls--> `validate_memory_pair()`  [EXTRACTED]
  tests/run.sh → minecraft-java/rootfs/usr/local/lib/ha-minecraft/common.sh
- `run.sh script` --calls--> `ensure_rcon_password()`  [EXTRACTED]
  tests/run.sh → minecraft-java/rootfs/usr/local/lib/ha-minecraft/common.sh
- `plugin_path()` --calls--> `safe_plugin_name()`  [INFERRED]
  minecraft-java/rootfs/usr/local/lib/ha-minecraft/plugin_browser.py → minecraft-java/rootfs/usr/local/lib/ha-minecraft/plugin_browser_jar.py

## Import Cycles
- None detected.

## Communities (35 total, 10 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.05
Nodes (134): active_server_label(), active_world_name(), append_event(), atomic_write_json(), atomic_write_text(), autokick_status(), backup_file(), bedrock_compatibility() (+126 more)

### Community 1 - "Community 1"
Cohesion: 0.02
Nodes (102): schema, active_world, allow_create_worlds, allow_flight, allow_nether, anti_xray_enabled, anti_xray_engine_mode, anti_xray_manage_defaults (+94 more)

### Community 2 - "Community 2"
Cohesion: 0.02
Nodes (82): options, active_world, allow_create_worlds, anti_xray_enabled, anti_xray_engine_mode, anti_xray_manage_defaults, anti_xray_manage_end, anti_xray_manage_nether (+74 more)

### Community 3 - "Community 3"
Cohesion: 0.10
Nodes (66): account_key(), account_name(), account_platform(), account_uuid(), append_event(), atomic_write_json(), collect_stats_progress(), command_quoted() (+58 more)

### Community 5 - "Community 5"
Cohesion: 0.08
Nodes (44): acquire_backup_lock(), backup_cooldown_active(), create_backup(), last_backup_marker(), restore_backup(), rotate_backups(), backup.sh script, validate_backup_keep_last() (+36 more)

### Community 6 - "Community 6"
Cohesion: 0.05
Nodes (45): badges, entity, name, type, content, entities, show_header_toggle, title (+37 more)

### Community 7 - "Community 7"
Cohesion: 0.07
Nodes (41): admin_signature(), backup_path(), backup_sidecar(), challenge_known_accounts(), checked_attr(), clear_pending_slot(), coerce_config_updates(), cookie_values() (+33 more)

### Community 8 - "Community 8"
Cohesion: 0.17
Nodes (12): clear_autorefresh_disabled(), enqueue_command(), load_options(), load_options_config_module(), load_permissions_module(), parse_urlencoded_form(), PluginBrowser, set_cookie_header() (+4 more)

### Community 10 - "Community 10"
Cohesion: 0.13
Nodes (35): account_target(), add_profile_to_group(), append_audit(), atomic_write_json(), classify_group(), command_registry(), create_group(), effective_permissions() (+27 more)

### Community 11 - "Community 11"
Cohesion: 0.07
Nodes (27): arch, boot, description, hassio_api, hassio_role, host_network, ingress, ingress_port (+19 more)

### Community 12 - "Community 12"
Cohesion: 0.06
Nodes (64): first_existing_config(), main(), parse_scalar(), read_simple_yaml(), backup_stats(), decode_varint(), directory_count(), first_config() (+56 more)

### Community 13 - "Community 13"
Cohesion: 0.10
Nodes (47): command_listener(), device(), discovery_entities(), encode_varint(), enqueue_command(), load_sensor_module(), main(), mqtt_packet() (+39 more)

### Community 14 - "Community 14"
Cohesion: 0.11
Nodes (32): backup_once(), check(), configure_geyser_config(), disable(), download_if_missing(), find_plugin(), load_yaml_map(), log() (+24 more)

### Community 15 - "Community 15"
Cohesion: 0.10
Nodes (20): device_class, icon, name, state, unique_id, command_line, sensor, availability (+12 more)

### Community 16 - "Community 16"
Cohesion: 0.13
Nodes (26): bool_select_input(), challenge_overview(), checkbox_input(), field_value(), load_challenge_module(), password_input(), render_admin_gate(), render_autorefresh_panel() (+18 more)

### Community 17 - "Community 17"
Cohesion: 0.10
Nodes (20): device_class, icon, name, state, unique_id, command_line, sensor, availability (+12 more)

### Community 19 - "Community 19"
Cohesion: 0.13
Nodes (17): needs, runs-on, steps, jobs, build-amd64, lint, runs-on, steps (+9 more)

### Community 21 - "Community 21"
Cohesion: 0.21
Nodes (16): banned_players(), online_players(), op_players(), parse_rcon_list(), render_action_result(), rcon_available(), rcon_command(), rcon_settings() (+8 more)

### Community 22 - "Community 22"
Cohesion: 0.32
Nodes (3): load_module(), SensorStatusTests, test_directory()

### Community 27 - "Community 27"
Cohesion: 0.20
Nodes (9): args, MC_IMAGE_TAG, build_from, aarch64, amd64, labels, org.opencontainers.image.description, org.opencontainers.image.source (+1 more)

### Community 29 - "Community 29"
Cohesion: 0.54
Nodes (6): make_world(), test_activate_missing_registered_world_blocks_when_creation_is_disabled(), test_activate_missing_registered_world_when_creation_is_allowed(), test_activate_uses_dynamic_world_id(), test_legacy_slots_migrate_without_touching_world_folders(), test_reconcile_marks_missing_and_adds_new_direct_worlds()

### Community 30 - "Community 30"
Cohesion: 0.48
Nodes (4): disable_plugin_jar(), folder_dir(), folder_key(), plugin_path()

### Community 32 - "Community 32"
Cohesion: 0.40
Nodes (5): admin_password(), admin_user_allowlist(), forwarded_user_summary(), forwarded_user_values(), matching_admin_user()

### Community 33 - "Community 33"
Cohesion: 0.70
Nodes (4): base_style(), load_security_module(), render_security_events_page(), render_security_punishments_page()

### Community 34 - "Community 34"
Cohesion: 0.50
Nodes (3): maintainer, name, url

## Knowledge Gaps
- **10 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `schema` connect `Community 1` to `Community 11`?**
  _High betweenness centrality (0.028) - this node is a cross-community bridge._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.050770811921891056 - nodes in this community are weakly interconnected._
- **Why does `SecurityTests` connect `Community 9` to `Community 24`?**
  _High betweenness centrality (0.027) - this node is a cross-community bridge._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.0196078431372549 - nodes in this community are weakly interconnected._
- **Why does `options` connect `Community 2` to `Community 11`?**
  _High betweenness centrality (0.025) - this node is a cross-community bridge._
- **Should `Community 2` be split into smaller, more focused modules?**
  _Cohesion score 0.024390243902439025 - nodes in this community are weakly interconnected._
- **Should `Community 3` be split into smaller, more focused modules?**
  _Cohesion score 0.09931798806479114 - nodes in this community are weakly interconnected._
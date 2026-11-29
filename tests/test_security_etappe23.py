#!/usr/bin/env python3
"""Etappe 2: offline backend regressions; scratch retained for HASEC."""
import hashlib
import importlib
import io
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / 'minecraft-java/rootfs/usr/local/lib/ha-minecraft'
sys.path.insert(0, str(LIB))
security = importlib.import_module('security')
service = importlib.import_module('plugin_service')
options_config = importlib.import_module('options_config')
browser = importlib.import_module('plugin_browser')
bedrock = importlib.import_module('bedrock')


def jar(name='GrimAC', version='2.0', template=False, paper=False):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(zipfile.ZipInfo('paper-plugin.yml' if paper else 'plugin.yml'), f'name: {name}\nversion: {version}\n')
        archive.writestr(zipfile.ZipInfo('padding'), b'x' * security.MIN_GRIM_JAR_BYTES)
        if template:
            archive.writestr(zipfile.ZipInfo('punishments.yml'), 'Punishments:\n  Movement:\n    checks: [Fly, Speed]\n    remove-violations-after: 60\n    commands: ["10:5 [alert]", "20:0 kick %player%", "30:0 ban %player%", "1:1 [setback]", "1:1 say public"]\n')
    return buffer.getvalue()


class SecurityEtappe2Tests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.hasec-tmp'
        scratch.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix='etappe2-', dir=scratch))
        self.paths = security.data_paths(self.root)
        self.options = {**options_config.PACKAGED_DEFAULTS, 'minecraft_version': '1.21', 'active_world': 'world'}
        network = patch('urllib.request.urlopen', side_effect=AssertionError('network forbidden'))
        network.start()
        self.addCleanup(network.stop)

    def install(self, content=None, **kwargs):
        content = content or jar()
        service.stage(self.root, content, service.digest(content), 'test-upload', explicit=True, **kwargs)
        service.apply_pending(self.root, controlled_start=True)
        return self.root / 'plugins' / (service.descriptor(content)['name'] + '.jar')

    def test_profile_defaults_validation_and_existing_kick_preserved(self):
        self.assertEqual(options_config.with_packaged_defaults({})['anticheat_profile'], 'balanced')
        self.assertFalse(options_config.PACKAGED_DEFAULTS['grim_kick_enabled'])
        self.assertTrue(options_config.with_packaged_defaults({'grim_kick_enabled': True})['grim_kick_enabled'])
        with self.assertRaises(ValueError):
            options_config.with_packaged_defaults({'anticheat_profile': 'unknown'})
        with self.assertRaises(ValueError):
            options_config.merge_supervisor_overrides({'eula': True, 'anticheat_profile': 'unknown'}, {})

    def test_pure_profile_and_tightening(self):
        original = {**self.options, 'grim_kick_enabled': True, 'grim_auto_update': True,
                    'grim_update_channel': 'beta', 'grim_public_alert_threshold': 2}
        before = dict(original)
        effective = security.effective_anticheat_config(original)
        self.assertEqual(original, before)
        self.assertFalse(effective['grim_kick_enabled'])
        self.assertFalse(effective['grim_auto_update'])
        self.assertFalse(effective['grim_auto_compatible_beta'])
        self.assertFalse(effective['grim_public_alerts'])
        self.assertEqual(effective['grim_public_alert_threshold'], 2)
        self.assertEqual(effective['grim_update_channel'], 'stable')
        self.assertEqual(security.effective_anticheat_config({'anticheat_profile': 'strict'})['grim_public_alert_interval'], 3)
        self.assertFalse(security.effective_anticheat_config({'anticheat_profile': 'off'})['security_enabled'])

    def test_profile_not_in_admin_ui(self):
        self.assertNotIn('name="anticheat_profile"', browser.render_config_panel(self.options))
        self.assertNotIn('anticheat_profile', browser.CONFIG_FIELDS if hasattr(browser, 'CONFIG_FIELDS') else [])

    def test_no_profile_can_kick_before_context_stage(self):
        config = security.read_autokick_config(self.paths)
        config['security_autokick']['enabled'] = True
        security.write_autokick_config(self.paths, config)
        with patch.object(security, 'rcon_command') as rcon:
            for profile in ('off', 'balanced', 'strict'):
                result = security.evaluate_grim_sanction(self.paths, {**self.options, 'anticheat_profile': profile,
                                                          'grim_kick_enabled': True}, 'Alice', vl=999)
                self.assertFalse(result['executed'])
            rcon.assert_not_called()

    def test_descriptor_identity_renamed_and_paper_descriptor(self):
        self.root.joinpath('plugins').mkdir()
        renamed = self.root / 'plugins/unrelated.jar'
        renamed.write_bytes(jar(paper=True))
        self.assertEqual(security.find_grim_jars(self.root / 'plugins'), [renamed])
        self.assertTrue(security.is_grim_jar(renamed))
        fake = self.root / 'plugins/GrimAC.jar'
        fake.write_bytes(jar('Other'))
        self.assertNotIn(fake, security.find_grim_jars(self.root / 'plugins'))

    def test_existing_manual_jar_has_honest_provenance_and_hash(self):
        plugins = self.root / 'plugins'
        plugins.mkdir()
        content = jar('Example')
        (plugins / 'renamed.jar').write_bytes(content)
        record = service.status(self.root, 'example')
        self.assertEqual(record['source'], 'legacy-local')
        self.assertFalse(record['managed'])
        self.assertEqual(record['sha512'], service.digest(content))
        self.assertEqual(record['version'], '2.0')

    def test_hash_required_all_sources_and_descriptor_required(self):
        for expected in ('', 'invalid', '0' * 128):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                service.stage(self.root, jar(), expected, 'remote')
        with self.assertRaises(zipfile.BadZipFile):
            service.stage(self.root, b'not jar', service.digest(b'not jar'), 'upload')
        self.assertFalse((self.root / 'plugins').exists())

    def test_queue_does_not_replace_active_until_start(self):
        active = self.install(jar(version='1.0'))
        content = jar(version='2.0')
        service.stage(self.root, content, service.digest(content), 'upload', explicit=True)
        self.assertEqual(active.read_bytes(), jar(version='1.0'))
        with self.assertRaises(ValueError):
            service.apply_pending(self.root)
        service.apply_pending(self.root, controlled_start=True)
        self.assertEqual(active.read_bytes(), content)
        self.assertEqual(service.status(self.root, 'grimac')['version'], '2.0')

    def test_staged_tamper_cannot_activate(self):
        content = jar()
        queued = service.stage(self.root, content, service.digest(content), 'upload', explicit=True)
        (self.root / 'plugin-service' / queued['file']).write_bytes(jar(version='evil'))
        with self.assertRaisesRegex(ValueError, 'SHA-512'):
            service.apply_pending(self.root, controlled_start=True)
        self.assertFalse(service.inventory(self.root, 'grimac'))

    def test_manual_disable_survives_security_and_remote_reconcile(self):
        active = self.install(managed=True)
        service.disable(self.root, 'grimac', user=True)
        self.assertTrue(active.exists())
        result = security.prepare_grim(self.options, self.paths)
        self.assertTrue(result['user_disabled'])
        service.apply_pending(self.root, controlled_start=True)
        self.assertFalse(active.exists())
        self.assertFalse(service.restore(self.root, 'grimac'))
        with self.assertRaisesRegex(ValueError, 'Nutzer'):
            service.stage(self.root, jar(), service.digest(jar()), 'auto', managed=True)
        self.assertTrue(service.restore(self.root, 'grimac', explicit=True))
        service.apply_pending(self.root, controlled_start=True)
        self.assertTrue(active.exists())

    def test_rollback_restores_jar_config_and_metadata(self):
        active = self.install(jar(version='1.0'))
        config = self.root / 'plugins/GrimAC/punishments.yml'
        config.parent.mkdir()
        config.write_text('user config', encoding='utf-8')
        service.stage(self.root, jar(), service.digest(jar()), 'upload', explicit=True)
        original = os.replace
        def fail_once(source, destination):
            if Path(destination) == active:
                raise OSError('injected activation failure')
            return original(source, destination)
        with patch.object(service.os, 'replace', side_effect=fail_once), self.assertRaises(OSError):
            service.apply_pending(self.root, controlled_start=True)
        self.assertEqual(active.read_bytes(), jar(version='1.0'))
        self.assertEqual(config.read_text(), 'user config')
        self.assertEqual(service.status(self.root, 'grimac')['version'], '1.0')
        self.assertIsNotNone(service.status(self.root, 'grimac')['pending'])

    def test_initial_punishments_from_build_preserve_setbacks_never_overwrite_user(self):
        content = jar(template=True)
        initial = security.grim_initial_config(content, self.options)
        document = security.yaml.safe_load(initial['punishments.yml'])['Punishments']['Movement']
        self.assertEqual(document['remove-violations-after'], 300)
        self.assertEqual(document['commands'], ['1:1 [setback]', '5:5 [alert]'])
        active = self.install(content, initial_config=initial)
        config = active.parent / 'GrimAC/punishments.yml'
        config.write_text('user owned', encoding='utf-8')
        self.install(content, initial_config=initial)
        self.assertEqual(config.read_text(), 'user owned')

    def test_modrinth_never_falls_back_or_uses_beta(self):
        releases = [{'version_type': 'release', 'game_versions': ['1.20'], 'loaders': ['paper'],
                     'files': [{'url': 'https://test.invalid/x', 'primary': True, 'hashes': {'sha512': 'a' * 128}}]}]
        with patch.object(service, 'remote_bytes', return_value=json.dumps(releases).encode()) as fetch:
            with self.assertRaises(ValueError):
                service.resolve_modrinth('plugin', '1.21')
            self.assertEqual(fetch.call_count, 1)
            with self.assertRaises(ValueError):
                service.resolve_modrinth('plugin', 'LATEST')
            self.assertEqual(fetch.call_count, 1)
            releases[0]['game_versions'] = ['1.21']
            releases[0]['version_type'] = 'beta'
        with patch.object(service, 'remote_bytes', return_value=json.dumps(releases).encode()):
            with self.assertRaises(ValueError):
                service.resolve_modrinth('plugin', '1.21')

    def test_modrinth_compatible_hash_passes_and_remote_bytes_checked(self):
        content = jar('Example')
        release = [{'version_type': 'release', 'game_versions': ['1.21'], 'loaders': ['paper'],
                    'files': [{'url': 'https://test.invalid/x', 'hashes': {'sha512': service.digest(content)}}]}]
        with patch.object(service, 'remote_bytes', side_effect=[json.dumps(release).encode(), content]):
            service.stage_remote(self.root, 'example', '1.21')
        self.assertEqual(service.status(self.root, 'example')['pending']['sha512'], service.digest(content))
        with patch.object(service, 'remote_bytes') as fetch, self.assertRaises(ValueError):
            service.stage_remote(self.root, 'https://test.invalid/nohash', '1.21')
        fetch.assert_not_called()

    def test_no_unattended_grim_install_or_replace(self):
        release = {'version': '2.0', 'url': 'https://test.invalid/x', 'source': 'modrinth', 'sha512': service.digest(jar())}
        with patch.object(security, 'latest_modrinth_grim_info', return_value={'stable': release, 'available': release, 'game_version_matched': True}), patch.object(security, 'download_file') as download:
            missing = security.prepare_grim(self.options, self.paths)
            self.assertIn('verified', missing['error'])
            self.install(jar(version='1.0'))
            security.prepare_grim({**self.options, 'grim_auto_update': True}, self.paths)
            download.assert_not_called()

    def test_explicit_grim_install_is_hash_checked_and_pending(self):
        content = jar(template=True)
        release = {'version': '2.0', 'url': 'https://test.invalid/x', 'source': 'modrinth', 'sha512': service.digest(content)}
        with patch.object(security, 'latest_modrinth_grim_info', return_value={'stable': release, 'available': release, 'game_version_matched': True}), patch.object(security, 'download_file', side_effect=lambda u,p:p.write_bytes(content)):
            result = security.prepare_grim({**self.options, '_grim_install_requested': True}, self.paths)
            self.assertFalse(result['installed'])
            self.assertTrue(result['restart_required'])
        service.apply_pending(self.root, controlled_start=True)
        self.assertEqual((self.root / 'plugins/GrimAC.jar').read_bytes(), content)

    def paper_defaults(self):
        path = self.root / 'config/paper-world-defaults.yml'
        path.parent.mkdir()
        path.write_text('anticheat:\n  anti-xray:\n    enabled: false\n    engine-mode: 1\n    hidden-blocks: [custom]\n    replacement-blocks: [stone]\n', encoding='utf-8')
        return path

    def test_anti_xray_world_overrides_and_end_off(self):
        self.paper_defaults()
        result = security.configure_anti_xray(self.options, self.paths)
        self.assertTrue(result['configured'])
        self.assertTrue(result['restart_required'])
        end = [v for v in result['worlds'].values() if v['dimension'] == 'end'][0]
        self.assertFalse(end['enabled'])
        override = self.root / 'world/paper-world.yml'
        override.write_text('anticheat:\n  anti-xray:\n    enabled: false\n', encoding='utf-8')
        self.assertFalse(security.anti_xray_status(self.options, self.paths)['configured'])

    def test_anti_xray_existing_path_not_protection_and_restart_persists(self):
        result = security.configure_anti_xray(self.options, self.paths)
        self.assertFalse(result['configured'])
        self.assertTrue(result['warnings'])
        self.assertTrue(security.configure_anti_xray(self.options, self.paths)['restart_required'])
        self.assertFalse(security.configure_anti_xray({**self.options, '_controlled_start': True}, self.paths)['restart_required'])

    def test_off_restores_only_owned_values_preserves_user_changes(self):
        path = self.paper_defaults()
        security.configure_anti_xray(self.options, self.paths)
        document = security.safe_load_yaml(path)
        document['anticheat']['anti-xray']['update-radius'] = 7
        path.write_text(security.dump_yaml(document), encoding='utf-8')
        security.configure_anti_xray({**self.options, 'security_enabled': False}, self.paths)
        anti = security.safe_load_yaml(path)['anticheat']['anti-xray']
        self.assertFalse(anti['enabled'])
        self.assertEqual(anti['engine-mode'], 1)
        self.assertEqual(anti['update-radius'], 7)
        self.assertEqual(anti['hidden-blocks'], ['custom'])

    def test_log_off_keeps_evaluation_and_cursor(self):
        log = self.root / 'logs/latest.log'
        log.parent.mkdir()
        log.write_text('', encoding='utf-8')
        options = {**self.options, 'grim_event_log_enabled': False}
        security.events_status(options, self.paths)
        log.write_text('[12:00:00] [Server thread/INFO]: [GrimAC] Alice failed Fly (x20)\n', encoding='utf-8')
        status = security.events_status(options, self.paths)
        self.assertFalse(status['enabled'])
        self.assertEqual(status['stored_entries'], 0)
        self.assertEqual(security.read_grim_state(self.paths)['players']['Alice']['check_counts']['Fly'], 1)
        security.events_status(options, self.paths)
        self.assertEqual(security.read_grim_state(self.paths)['players']['Alice']['check_counts']['Fly'], 1)

    def test_status_without_state_does_not_install(self):
        with patch.object(security, 'prepare_security') as prepare, patch.object(service, 'stage') as stage:
            security.get_security_status(self.options, self.paths)
            prepare.assert_not_called()
            stage.assert_not_called()

    def test_kick_display_needs_actual_runtime(self):
        self.paths['punishments'].parent.mkdir(parents=True)
        self.paths['punishments'].write_text('Punishments:\n  Fly:\n    commands: ["1:1 kick %player%"]\n', encoding='utf-8')
        with patch.object(security, 'parse_grim_runtime_status', return_value={'healthy': None}):
            self.assertFalse(security.punishments_status(self.options, self.paths)['kick_actions_detected'])
        with patch.object(security, 'parse_grim_runtime_status', return_value={'healthy': True}):
            self.assertTrue(security.punishments_status(self.options, self.paths)['kick_actions_detected'])

    def test_punishment_status_ignores_comments_and_message_arguments(self):
        path = self.paths['punishments']
        path.parent.mkdir(parents=True)
        path.write_text('''# kick %player%, ban %player% and tellraw @a are examples
Punishments:
  Movement:
    commands:
      - "5:5 [alert] kick %player%"
      - "5:5 tellraw @s kick %player%"
      - "5:5 say ban %player%"
''', encoding='utf-8')
        before = path.read_bytes()
        with patch.object(security, 'parse_grim_runtime_status', return_value={'healthy': True}):
            status = security.punishments_status(self.options, self.paths)
        self.assertFalse(status['plugin_kick_actions_detected'])
        self.assertFalse(status['kick_actions_detected'])
        self.assertFalse(status['ban_actions_detected'])
        self.assertFalse(status['public_alerts_detected'])
        self.assertEqual(path.read_bytes(), before)

    def test_punishment_status_requires_scheduled_executable_commands(self):
        path = self.paths['punishments']
        path.parent.mkdir(parents=True)
        with patch.object(security, 'parse_grim_runtime_status', return_value={'healthy': True}):
            for commands, kick, ban, public in [
                (['kick %player%', 'ban %player%', 'tellraw @a {}'], False, False, False),
                (['20:0 minecraft:kick %player%', '30:0 minecraft:ban %player%', '5:5 minecraft:tellraw @a {}'], True, True, True),
                (['20:0 kick %player%', '30:0 ban %player%', '5:5 tellraw @a {}'], True, True, True),
            ]:
                with self.subTest(commands=commands):
                    path.write_text(security.dump_yaml({'Punishments': {'Movement': {'commands': commands}}}), encoding='utf-8')
                    status = security.punishments_status(self.options, self.paths)
                    self.assertEqual(status['kick_actions_detected'], kick)
                    self.assertEqual(status['ban_actions_detected'], ban)
                    self.assertEqual(status['public_alerts_detected'], public)
            path.write_text('Punishments:\n  Movement:\n    commands: ["20:0 kick %player%"]\n  Broken: []\n', encoding='utf-8')
            status = security.punishments_status(self.options, self.paths)
            self.assertFalse(status['valid'])
            self.assertFalse(status['kick_actions_detected'])

    def test_vanilla_stats_from_runtime_not_media(self):
        runtime = self.root / 'runtime'
        (runtime / 'world/stats').mkdir(parents=True)
        (self.root / 'world/stats').mkdir(parents=True)
        with patch.dict(os.environ, {'RUNTIME_DATA_DIR': str(runtime)}):
            dirs = security.xray_stats_dirs(self.paths, {**self.options, 'server_type': 'VANILLA'})
        self.assertEqual(dirs, [runtime / 'world/stats'])

    def test_hardening_fills_missing_preserves_explicit_and_flight(self):
        path = self.root / 'server.properties'
        path.write_text('online-mode=false\nallow-flight=true\nmax-tick-time=12345\n', encoding='utf-8')
        values = security.harden_server_properties(path, {})
        self.assertEqual(values['online-mode'], 'false')
        self.assertEqual(values['max-tick-time'], '12345')
        self.assertEqual(values['enforce-secure-profile'], 'true')
        self.assertEqual(values['network-compression-threshold'], '256')
        self.assertEqual(values['prevent-proxy-connections'], 'false')
        self.assertIn('allow-flight=true', path.read_text())
        before = path.read_bytes()
        security.harden_server_properties(path, {})
        self.assertEqual(path.read_bytes(), before)
        cross = security.harden_server_properties(self.root / 'cross.properties', {'bedrock_enabled': True})
        self.assertNotIn('enforce-secure-profile', cross)

    def test_bedrock_refuses_manual_disable_and_unhashed_download(self):
        self.install(jar('Geyser-Spigot'))
        service.disable(self.root, 'geyser-spigot', user=True)
        with self.assertRaisesRegex(RuntimeError, 'Nutzer'):
            bedrock.prepare(self.root, 19132, '1.21')
        with self.assertRaisesRegex(ValueError, 'SHA-512|sha512'):
            bedrock.download_if_missing(self.root / 'plugins/new.jar', 'https://invalid.example/file', 'test')


    def test_aborted_transaction_recovers_before_next_apply(self):
        active = self.install(jar(version='1.0'))
        config = active.parent / 'GrimAC/punishments.yml'
        config.parent.mkdir()
        config.write_text('user settings', encoding='utf-8')
        service.stage(self.root, jar(), service.digest(jar()), 'upload', explicit=True)
        original = os.replace
        def interrupt(source, target):
            if Path(target) == active:
                raise KeyboardInterrupt('process interrupted')
            return original(source, target)
        with patch.object(service.os, 'replace', side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            service.apply_pending(self.root, controlled_start=True)
        self.assertTrue(service.read_json(self.root / 'plugin-service/transaction.json', {}))
        service.apply_pending(self.root, controlled_start=True)
        self.assertEqual(active.read_bytes(), jar())
        self.assertEqual(config.read_text(), 'user settings')
        self.assertEqual(service.read_json(self.root / 'plugin-service/transaction.json', {}), {})

    def interrupt_plugin_update(self):
        active = self.install(jar(version='1.0'))
        service.stage(self.root, jar(), service.digest(jar()), 'upload', explicit=True)
        original = os.replace

        def interrupt(source, target):
            if Path(target) == active:
                raise KeyboardInterrupt('process interrupted')
            return original(source, target)

        with patch.object(service.os, 'replace', side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            service.apply_pending(self.root, controlled_start=True)
        return active

    def test_recovery_preserves_user_disable_after_interrupted_update(self):
        self.interrupt_plugin_update()
        service.disable(self.root, 'grimac', user=True)
        service.apply_pending(self.root, controlled_start=True)
        self.assertFalse(service.inventory(self.root, 'grimac'))
        self.assertTrue(service.status(self.root, 'grimac')['user_disabled'])

    def test_recovery_preserves_uploads_after_interrupted_update(self):
        active = self.interrupt_plugin_update()
        latest = jar(version='3.0')
        extra = jar('Example')
        service.stage(self.root, latest, service.digest(latest), 'upload', explicit=True)
        service.stage(self.root, extra, service.digest(extra), 'upload', explicit=True)
        service.apply_pending(self.root, controlled_start=True)
        self.assertEqual(active.read_bytes(), latest)
        self.assertEqual(service.inventory(self.root, 'example')[0].read_bytes(), extra)
        self.assertIsNone(service.status(self.root, 'grimac')['pending'])
        self.assertIsNone(service.status(self.root, 'example')['pending'])

    def test_parallel_staging_preserves_both_requests(self):
        def stage(name):
            content = jar(name)
            service.stage(self.root, content, service.digest(content), 'upload', explicit=True)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(stage, ['Alpha', 'Beta']))
        service.apply_pending(self.root, controlled_start=True)
        self.assertTrue(service.inventory(self.root, 'alpha'))
        self.assertTrue(service.inventory(self.root, 'beta'))

    def test_renamed_duplicate_identity_replaced_once(self):
        active = self.install(jar(version='1.0'))
        active.rename(active.with_name('renamed.jar'))
        (active.parent / 'second.jar').write_bytes(jar(version='1.0'))
        self.install(jar(version='2.0'))
        self.assertEqual(service.inventory(self.root, 'grimac'), [active])

    def test_queued_explicit_update_not_overwritten_by_startup_source(self):
        self.install(jar('Example', '1.0'))
        content = jar('Example', 'chosen')
        service.stage(self.root, content, service.digest(content), 'browser-upload', explicit=True)
        other = jar('Example', 'automatic')
        service.stage(self.root, other, service.digest(other), 'startup', managed=True)
        service.apply_pending(self.root, controlled_start=True)
        self.assertEqual((self.root / 'plugins/Example.jar').read_bytes(), content)

    def test_restore_selects_recorded_hash_among_older_archives(self):
        self.install(jar('Example', 'old'), managed=True)
        active = self.install(jar('Example', 'new'), managed=True)
        service.disable(self.root, 'example', user=False)
        service.apply_pending(self.root, controlled_start=True)
        self.assertTrue(service.restore(self.root, 'example'))
        service.apply_pending(self.root, controlled_start=True)
        self.assertEqual(active.read_bytes(), jar('Example', 'new'))

    def test_enable_cancels_pending_user_disable_before_restart(self):
        active = self.install(managed=True)
        service.disable(self.root, 'grimac', user=True)
        self.assertTrue(service.restore(self.root, 'grimac', explicit=True))
        service.apply_pending(self.root, controlled_start=True)
        self.assertTrue(active.exists())
        self.assertFalse(service.status(self.root, 'grimac')['user_disabled'])

    def test_startup_source_respects_legacy_browser_disable(self):
        disabled = self.root / 'plugins-disabled'
        disabled.mkdir()
        content = jar('Example')
        (disabled / 'renamed.jar').write_bytes(content)
        with self.assertRaisesRegex(ValueError, 'Nutzer'):
            service.stage(self.root, content, service.digest(content), 'startup', managed=True)

    def test_throttle_direct_proxy_geyser_and_user_values(self):
        self.assertEqual(security.configure_connection_throttle(self.root)['value'], 4000)
        (self.root / 'bukkit.yml').write_text('settings: {connection-throttle: -1}\n', encoding='utf-8')
        self.assertEqual(security.configure_connection_throttle(self.root)['value'], -1)
        for proxy in ('bungee', 'velocity', 'geyser', 'bedrock'):
            root = self.root / proxy
            root.mkdir()
            if proxy == 'bungee':
                (root / 'spigot.yml').write_text('settings: {bungeecord: true}\n', encoding='utf-8')
            if proxy == 'velocity':
                (root / 'config').mkdir()
                (root / 'config/paper-global.yml').write_text('proxies: {velocity: {enabled: true}}\n', encoding='utf-8')
            if proxy == 'geyser':
                (root / 'plugins').mkdir()
                (root / 'plugins/renamed.jar').write_bytes(jar('Geyser-Spigot'))
            self.assertFalse(security.configure_connection_throttle(root, proxy == 'bedrock')['changed'])
            self.assertFalse((root / 'bukkit.yml').exists())

    def test_legacy_owned_anti_xray_is_disabled(self):
        path = self.paper_defaults()
        data = security.safe_load_yaml(path)
        data['anticheat']['anti-xray']['enabled'] = True
        path.write_text(security.dump_yaml(data), encoding='utf-8')
        security.write_state(self.paths, {'security': {'anti_xray': {'requested': True,
                             'config_files': [str(path.relative_to(self.root))]}}})
        security.configure_anti_xray({**self.options, 'anticheat_profile': 'off'}, self.paths)
        self.assertFalse(security.safe_load_yaml(path)['anticheat']['anti-xray']['enabled'])

    def test_nether_override_can_disprove_overall_protection(self):
        self.paper_defaults()
        security.configure_anti_xray(self.options, self.paths)
        path = self.root / 'world_nether/paper-world.yml'
        path.write_text('anticheat: {anti-xray: {enabled: false}}\n', encoding='utf-8')
        self.assertFalse(security.anti_xray_status(self.options, self.paths)['configured'])

    def test_logging_off_retains_old_display_but_appends_nothing(self):
        security.append_event(self.paths, {'action': 'previous'})
        before = self.paths['events'].read_bytes()
        log = self.root / 'logs/latest.log'
        log.parent.mkdir()
        log.write_text('', encoding='utf-8')
        options = {**self.options, 'grim_event_log_enabled': False}
        security.events_status(options, self.paths)
        log.write_text('[12:00:00] [Server thread/INFO]: [GrimAC] Alice failed Fly (x20)\n', encoding='utf-8')
        security.events_status(options, self.paths)
        self.assertEqual(self.paths['events'].read_bytes(), before)
        self.assertEqual(security.read_grim_state(self.paths)['players']['Alice']['check_counts']['Fly'], 1)

    def test_public_alert_request_is_blocked(self):
        with patch.object(security, 'rcon_command') as rcon:
            result = security.rcon_security_alert({**self.options, 'rcon_alert_target': 'all'}, 'say public', self.paths)
        self.assertFalse(result['sent'])
        rcon.assert_not_called()

    def test_status_without_state_respects_grim_switch_and_real_pending_work(self):
        with patch.object(security, 'prepare_security') as prepare:
            status = security.get_security_status({**self.options, 'grim_enabled': False}, self.paths)
        prepare.assert_not_called()
        self.assertFalse(status['grim']['requested'])
        self.assertFalse(status['restart_required'])
        self.assertFalse(status['grim']['installed'])

    def test_status_refreshes_installed_version_and_manual_disable_without_prepare(self):
        active = self.install(jar(version='1.0'))
        security.write_state(self.paths, {'security': {'grim': {'installed': True, 'installed_version': '1.0',
                                                        'latest_available_version': '2.0', 'update_available': True}}})
        self.install(jar(version='2.0'))
        status = security.get_security_status(self.options, self.paths)
        self.assertEqual(status['grim']['installed_version'], '2.0')
        self.assertFalse(status['grim']['update_available'])
        service.disable(self.root, 'grimac', user=True)
        status = security.get_security_status(self.options, self.paths)
        self.assertTrue(status['grim']['user_disabled'])
        self.assertTrue(status['restart_required'])
        self.assertTrue(active.exists())
        service.apply_pending(self.root, controlled_start=True)
        status = security.get_security_status(self.options, self.paths)
        self.assertFalse(status['grim']['installed'])
        self.assertIsNone(status['grim']['installed_version'])
        self.assertFalse(status['restart_required'])

    def test_off_restores_legacy_managed_world_after_world_switch(self):
        old_world = self.root / 'previous/paper-world.yml'
        old_world.parent.mkdir()
        old_world.write_text('anticheat: {anti-xray: {enabled: true}}\n', encoding='utf-8')
        security.write_state(self.paths, {'security': {'anti_xray': {'requested': True,
                             'config_files': ['previous/paper-world.yml']}}})
        result = security.configure_anti_xray({**self.options, 'anticheat_profile': 'off'}, self.paths)
        self.assertFalse(security.safe_load_yaml(old_world)['anticheat']['anti-xray']['enabled'])
        self.assertTrue(result['restart_required'])

    def test_legacy_anti_xray_record_cannot_leave_data_root(self):
        outside = self.root / 'outside.yml'
        outside.write_text('anticheat: {anti-xray: {enabled: true}}\n', encoding='utf-8')
        before = outside.read_bytes()
        paths = security.data_paths(self.root / 'data')
        security.write_state(paths, {'security': {'anti_xray': {'requested': True,
                             'config_files': ['../outside.yml']}}})
        with self.assertRaisesRegex(ValueError, 'data root'):
            security.configure_anti_xray({**self.options, 'anticheat_profile': 'off'}, paths)
        self.assertEqual(outside.read_bytes(), before)

    def test_startup_shell_forwards_sources_but_clears_plugins_variable(self):
        controller = (ROOT / 'minecraft-java/rootfs/usr/local/bin/ha-minecraft').read_text(encoding='utf-8')
        start = controller.index('configure_server_environment() {')
        end = controller.index('\nprepare_bedrock_support()', start)
        bash = os.environ.get('HA_TEST_BASH') or os.environ.get('FIX_B_BASH')
        if not bash:
            bash = 'C:/Program Files/Git/bin/bash.exe' if os.name == 'nt' else 'bash'
        script = r'''set -eu
opt() { printf '%s' "${2:-}"; }
bool_opt() { printf FALSE; }
validate_memory_pair() { :; }
ensure_rcon_password() { :; }
prepare_data_dir() { :; }
run_migration() { :; }
load_active_world_runtime() { :; }
canonical_media_world_name() { printf world; }
link_data_storage() { :; }
prepare_luckperms_storage_config() { :; }
prepare_tab_title_config() { :; }
ensure_jvm_system_property() { :; }
combine_csv() { :; }
combine_lines() { printf '%s\n%s' "$1" "$2"; }
managed_plugin_slugs() { printf example; }
build_plugin_list() { printf 'https://example.invalid/a#sha512=hash'; }
log() { :; }
EULA=TRUE
SERVER_TYPE=PAPER
MINECRAFT_VERSION=1.21
LEVEL_NAME=world
ALLOW_CREATE_WORLDS=FALSE
MEMORY_INITIAL=1G
MEMORY_MAX=2G
SERVER_NAME=Test
SERVER_OWNER=''
PLUGIN_PRESET=NONE
ENABLE_RCON=FALSE
RCON_PASSWORD=''
RCON_PORT=25575
RCON_MESSAGE_BACKUP_SAVE=''
SERVER_PORT=25565
ACTIVE_WORLD_ID=world
ACTIVE_WORLD_SOURCE=test
PLUGIN_ENV_REQUESTS='https://example.invalid/env#sha512=hash'
''' + controller[start:end] + r'''
configure_server_environment
[[ -z "$PLUGINS" ]]
[[ "$PLUGIN_REQUESTS" == *'/a#sha512=hash'* ]]
[[ "$PLUGIN_REQUESTS" == *'/env#sha512=hash'* ]]
'''
        env = dict(os.environ, TEMP=str(self.root), TMP=str(self.root))
        result = subprocess.run([bash, '-c', script], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()

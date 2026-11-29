#!/usr/bin/env python3
"""grim_initial_config: Grim 2.3.74 layout (punishments/en.yml) and legacy punishments.yml."""
import importlib
import io
from pathlib import Path
import sys
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / 'minecraft-java/rootfs/usr/local/lib/ha-minecraft'
sys.path.insert(0, str(LIB))
security = importlib.import_module('security')
options_config = importlib.import_module('options_config')

EN_TEMPLATE = '''Punishments:
  Simulation:
    remove-violations-after: 300
    checks:
      - "Simulation"
      - "GroundSpoof"
      - "Timer"
      - "TimerLimit"
      - "NoFall"
    # Threshold:Interval Command  (M > 0: bei N, N+M, ...; M = 0: einmal bei N)
    commands:
      - "100:40 [alert]"
      - "1:1 [log]"
      - "100:100 [webhook]"
      - "100:100 [proxy]"
      - "5:0 kick %player%"
      - "6:0 ban %player%"
      - "7:0 say hallo"
'''


def build(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


class GrimInitialConfigTests(unittest.TestCase):
    def setUp(self):
        self.options = {**options_config.PACKAGED_DEFAULTS}

    def commands(self, result):
        return security.yaml.safe_load(result['punishments.yml'])['Punishments']['Simulation']['commands']

    def test_new_layout_en_yml(self):
        result = security.grim_initial_config(build({'punishments/en.yml': EN_TEMPLATE, 'punishments/de.yml': 'x: ['}), self.options)
        commands = self.commands(result)
        policy = security.effective_anticheat_config(self.options)
        own = f"{policy['grim_public_alert_threshold']}:{policy['grim_public_alert_interval']} [alert]"
        self.assertEqual(commands, ['1:1 [log]', own])
        doc = security.yaml.safe_load(result['punishments.yml'])['Punishments']['Simulation']
        self.assertEqual(doc['remove-violations-after'], 300)
        self.assertIn('Timer', doc['checks'])

    def test_never_adopts_dangerous_commands(self):
        for layout in ('punishments.yml', 'punishments/en.yml'):
            text = EN_TEMPLATE.replace('[alert]', '[alert]')
            commands = self.commands(security.grim_initial_config(build({layout: text}), self.options))
            joined = ' '.join(commands)
            for bad in ('kick', 'ban', 'webhook', 'proxy', 'say'):
                self.assertNotIn(bad, joined)
            self.assertEqual(sum('[alert]' in c for c in commands), 1)

    def test_legacy_layout_wins_and_keeps_setback(self):
        legacy = 'Punishments:\n  Simulation:\n    checks: [Timer]\n    commands: ["1:1 [setback]", "9:9 kick %player%"]\n'
        result = security.grim_initial_config(build({'punishments.yml': legacy, 'punishments/en.yml': EN_TEMPLATE}), self.options)
        commands = self.commands(result)
        self.assertEqual(commands[0], '1:1 [setback]')
        self.assertNotIn('[log]', ' '.join(commands))
        self.assertEqual(len(commands), 2)

    def test_missing_templates(self):
        self.assertEqual(security.grim_initial_config(build({'plugin.yml': 'name: GrimAC\n'}), self.options), {})

    def test_too_large(self):
        for layout in ('punishments.yml', 'punishments/en.yml'):
            big = EN_TEMPLATE + '# ' + 'x' * security.MAX_YAML_BYTES + '\n'
            with self.assertRaises(ValueError):
                security.grim_initial_config(build({layout: big}), self.options)

    def test_invalid_structure(self):
        for text in ('- a\n', 'Punishments: 3\n'):
            with self.assertRaises(ValueError):
                security.grim_initial_config(build({'punishments/en.yml': text}), self.options)


if __name__ == '__main__':
    unittest.main()

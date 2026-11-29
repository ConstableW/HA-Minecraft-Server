#!/usr/bin/env python3
"""Approved challenge UI and weekly rotation: real API/files, fake HTTP and RCON."""
import copy
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from challenge_testlib import ROOT, T0, TZ, api, machine, rewards
from test_challenge_handler import load_plugin_browser


class Elements(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class Case(unittest.TestCase):
    def setUp(self):
        folder = ROOT / '.hasec-tmp'
        folder.mkdir(exist_ok=True)
        self.data = Path(tempfile.mkdtemp(prefix='challenge-ui-', dir=folder))
        self.paths = api.data_paths(self.data)

    def form(self, source='weitwanderer', **changes):
        model = api.form_model(self.paths, source)
        form = {'source_id': source, 'duration_days': '7', 'start_local': '', 'reward_id': 'source', 'exclude_ops': 'true'}
        form.update({f'target_{index}': str(goal['target_value']) for index, goal in enumerate(model['objectives'])})
        form.update(changes)
        return form

    def tick(self, now, **kwargs):
        return machine.scheduler_tick(self.paths, now=now, tz_name=TZ, **kwargs)


class FormTests(Case):
    def test_units_round_trip_once_through_real_form(self):
        for template, value, unit, raw in [('weitwanderer', '5000', 'm', 500000), ('tagesspieler', '120', 'min', 144000), ('marathon', '42200', 'm', 4220000)]:
            with self.subTest(template=template):
                form = self.form(template, target_0=value)
                preview = api.preview_form(self.paths, form, T0, TZ)
                self.assertTrue(preview['valid'], preview)
                self.assertEqual(preview['challenge']['objectives'][0]['target'], raw)
                saved = api.submit_form(self.paths, form, 'launch', T0, TZ)
                self.assertEqual(saved['objectives'][0]['target'], raw)
                self.assertEqual(saved['objectives'][0]['target_unit'], unit)
                status = next(item for item in api.list_status(self.paths, T0, TZ)['active'] if item['challenge_id'] == saved['challenge_id'])
                self.assertEqual(status['objectives'][0]['target_value'], int(value))
                exported = json.loads(api.submit_form(self.paths, form, 'export', T0, TZ))
                self.assertNotIn('target', exported['challenges'][0]['objectives'][0])
                imported = api.import_json(self.paths, json.dumps(exported), T0, TZ)['imported'][0]
                self.assertEqual(machine.get_challenge_raw(self.paths, imported)['objectives'][0]['target'], raw)

    def test_every_template_can_preview_save_and_restart_with_all_goals(self):
        for item in api.list_templates():
            form = self.form(item['id'])
            preview = api.preview_form(self.paths, form, T0, TZ)
            self.assertTrue(preview['valid'], (item['id'], preview))
            saved = api.submit_form(self.paths, form, 'save_template', T0, TZ)
            self.assertEqual(saved['status'], 'draft')
            custom = self.form('saved:' + saved['challenge_id'])
            restarted = api.submit_form(self.paths, custom, 'launch', T0, TZ)
            self.assertEqual(restarted['objectives'], saved['objectives'])
        self.assertEqual(len(api.saved_templates(self.paths)), 24)

    def test_rejects_invalid_inputs_before_any_write(self):
        for change in [{'target_0': '0'}, {'target_0': 'NaN'}, {'target_0': '1.5'}, {'target_0': '9' * 400}, {'duration_days': '-1'}, {'duration_days': '366'}, {'duration_days': 'inf'}, {'start_local': '2026-02-30T12:00'}, {'start_local': '2026-07-01T12:00Z'}, {'reward_id': 'op @a'}, {'exclude_ops': 'maybe'}, {'source_id': 'unknown'}]:
            with self.subTest(change=change):
                form = self.form(**change)
                with self.assertRaises(ValueError):
                    api.submit_form(self.paths, form, 'launch', T0, TZ)
                self.assertFalse(api.preview_form(self.paths, form, T0, TZ)['valid'])
        self.assertEqual(machine.load_challenges(self.paths)['challenges'], [])

    def test_local_start_and_preview_are_from_same_payload(self):
        form = self.form(start_local='2026-07-03T18:00', target_0='1234')
        preview = api.preview_form(self.paths, form, T0, TZ)
        saved = api.submit_form(self.paths, form, 'launch', T0, TZ)
        self.assertEqual(saved['status'], 'planned')
        self.assertEqual(saved['start_at'], '2026-07-03T16:00:00Z')
        self.assertIn('1.234 m', preview['login_preview'])
        self.assertIn('reihum:', preview['login_preview'])
        expected = ''.join(part['text'] for part in machine.login_message_components(saved, TZ, machine.load_reward_state(self.paths)))
        self.assertEqual(preview['login_preview'], expected)
        self.assertEqual(len(self.tick(T0 + timedelta(days=3))['started']), 1)

    def test_html_decimal_is_not_a_german_thousands_separator(self):
        saved = api.submit_form(self.paths, self.form(duration_days='0.125'), 'launch', T0, TZ)
        self.assertEqual(saved['duration_seconds'], 3 * 3600)
        with self.assertRaises(ValueError):
            api.submit_form(self.paths, self.form(target_0='1.234'), 'launch', T0, TZ)

    def test_untrusted_runtime_and_units_are_not_form_inputs(self):
        form = self.form(status='active', target='42', target_unit='cm', winner_profile_id='attacker', exclude_ops='false')
        saved = api.submit_form(self.paths, form, 'save_template', T0, TZ)
        self.assertEqual(saved['status'], 'draft')
        self.assertEqual(saved['objectives'][0]['target'], 500000)
        self.assertNotIn('winner_profile_id', saved)
        self.assertFalse(saved['exclude_ops'])


class RotationTests(Case):
    def start_rotation(self, **kwargs):
        return api.start_package(self.paths, 'dauerrotation', now=T0, tz_name=TZ, **kwargs)

    def test_weekly_boundary_restart_and_persistent_round_robin(self):
        first = self.start_rotation()
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]['template_id'], 'tagesspieler')
        self.assertEqual(self.start_rotation(), [])
        self.assertEqual(self.tick(T0 + timedelta(days=7, seconds=-1))['started'], [])
        order = ['tagesspieler']
        for week in range(1, 5):
            paths = api.data_paths(self.data)  # Reopen from disk as after restart.
            now = T0 + timedelta(weeks=week)
            result = machine.scheduler_tick(paths, now=now)
            self.assertEqual(len(result['started']), 1)
            order.append(machine.get_challenge_raw(paths, result['started'][0])['template_id'])
            self.assertEqual(machine.scheduler_tick(api.data_paths(self.data), now=now)['started'], [])
        self.assertEqual(order, ['tagesspieler', 'sprintkoenig', 'angler', 'tagesspieler', 'sprintkoenig'])

    def test_long_outage_has_one_catchup_and_no_series(self):
        self.start_rotation()
        now = T0 + timedelta(weeks=5, days=2)
        result = self.tick(now)
        self.assertEqual(len(result['started']), 1)
        self.assertEqual(self.tick(now + timedelta(seconds=10))['started'], [])
        rotation = machine.load_challenges(self.paths)['weekly_rotation']
        self.assertEqual(rotation['cursor'], 2)
        self.assertEqual(rotation['next_at'], machine.iso(T0 + timedelta(weeks=6)))

    def test_scheduled_activation_survives_restart_and_local_dst(self):
        self.assertEqual(self.start_rotation(start_local='2026-10-25T02:30'), [])
        due = machine.local_to_utc('2026-10-25T02:30', TZ)
        self.assertEqual(machine.load_challenges(self.paths)['weekly_rotation']['next_at'], machine.iso(due))
        self.assertEqual(self.tick(due - timedelta(seconds=1))['started'], [])
        self.assertEqual(len(self.tick(due)['started']), 1)
        self.assertEqual(self.tick(due)['started'], [])

    def test_crash_after_queue_is_recovered_without_duplicate_even_weeks_later(self):
        self.start_rotation()
        due = T0 + timedelta(weeks=1)
        queued = machine.queue_rotation_due(self.paths, due)
        self.assertEqual(len(queued), 1)
        result = self.tick(due + timedelta(weeks=3))
        self.assertEqual(result['started'], queued)
        self.assertEqual(machine.load_challenges(self.paths)['weekly_rotation']['cursor'], 2)
        self.assertEqual(self.tick(due + timedelta(weeks=3, seconds=1))['started'], [])

    def test_failed_atomic_write_does_not_consume_week_or_cursor(self):
        self.start_rotation()
        before = self.paths['challenges'].read_bytes()
        with patch.object(machine, 'atomic_write_json', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                machine.queue_rotation_due(self.paths, T0 + timedelta(weeks=1))
        self.assertEqual(self.paths['challenges'].read_bytes(), before)
        self.assertEqual(len(self.tick(T0 + timedelta(weeks=1))['started']), 1)

    def test_concurrent_schedulers_queue_once(self):
        self.start_rotation()
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: machine.queue_rotation_due(self.paths, T0 + timedelta(weeks=1)), range(2)))
        data = machine.load_challenges(self.paths)
        self.assertEqual(len(data['challenges']), 2)
        self.assertEqual(data['weekly_rotation']['cursor'], 2)

    def test_end_stops_rotation_and_reactivation_keeps_cursor(self):
        first = self.start_rotation()[0]
        api.end(self.paths, first['challenge_id'], T0 + timedelta(hours=1))
        self.assertFalse(api.rotation_status(self.paths)['enabled'])
        self.assertEqual(self.tick(T0 + timedelta(weeks=3))['started'], [])
        next_run = api.start_package(self.paths, 'dauerrotation', now=T0 + timedelta(weeks=3))[0]
        self.assertEqual(next_run['template_id'], 'sprintkoenig')

    def test_stop_scheduled_and_crash_queued_rotation(self):
        self.start_rotation(start_local='2026-07-02T12:00')
        api.stop_rotation(self.paths)
        self.assertEqual(self.tick(T0 + timedelta(weeks=1))['started'], [])
        self.start_rotation()
        machine.queue_rotation_due(self.paths, T0 + timedelta(weeks=1))
        api.stop_rotation(self.paths)
        self.assertEqual(self.tick(T0 + timedelta(weeks=1))['started'], [])

    def test_rcon_outage_leaves_pending_grant_attempts_untouched(self):
        self.start_rotation()
        state = machine.load_reward_state(self.paths)
        rewards.queue_grants(state, {'challenge_id': 'probe', 'name': 'Probe', 'reward_pool': {'selection': 'fixed', 'bundles': [[{'type': 'xp_levels', 'levels': 2}]]}}, [{'profile_id': 'player', 'name': 'Player'}], T0)
        machine.save_reward_state(self.paths, state)
        before = copy.deepcopy(state['grants'])
        result = self.tick(T0 + timedelta(weeks=1), executor=lambda command: (False, 'connection refused'))
        self.assertFalse(result['rcon_available'])
        self.assertEqual(machine.load_reward_state(self.paths)['grants'], before)
        self.assertEqual(result['started'], [])
        self.assertEqual(machine.load_challenges(self.paths)['weekly_rotation']['cursor'], 1)
        recovered = self.tick(T0 + timedelta(weeks=2), executor=lambda command: (True, 'There are 0 of a max of 20 players online:'))
        self.assertEqual(len(recovered['started']), 1)
        self.assertEqual(machine.load_challenges(self.paths)['weekly_rotation']['cursor'], 2)


class HandlerRenderingTests(Case):
    def setUp(self):
        super().setUp()
        self.pb = load_plugin_browser(self.data)
        self.pb.load_options = lambda: {'timezone': TZ}
        self.pb.load_challenge_api_module = lambda: api
        self.handler = object.__new__(self.pb.PluginBrowser)
        self.messages = []
        self.responses = []
        self.handler.is_admin = lambda options: True
        self.handler.render_index = lambda message='', **kwargs: self.messages.append((message, kwargs))
        self.handler.send_json = lambda payload, *args: self.responses.append(payload)
        self.pb.parse_urlencoded_form = lambda handler: self.input

    def act(self, action, **form):
        self.input = form
        self.handler.challenge_action(action)

    def test_non_admin_cannot_mutate_any_action_even_forged_post(self):
        self.handler.is_admin = lambda options: False
        for action in ['launch', 'save_template', 'export', 'start_package', 'stop_rotation', 'duplicate', 'pause', 'resume', 'complete', 'cancel', 'delete', 'save_challenge', 'start']:
            self.act(action, **self.form())
            self.assertIn('nur im Adminmodus', self.messages[-1][0])
        self.assertEqual(machine.load_challenges(self.paths)['challenges'], [])

    def test_render_admin_and_readonly_and_escapes_names(self):
        saved = api.create_from_template(self.paths, 'weitwanderer', {'name': '<script>alert(1)</script>'}, now=T0)
        api.start(self.paths, saved['challenge_id'], T0)
        readonly = self.pb.render_challenges_panel({}, {'timezone': TZ}, False)
        tags = Elements(readonly).tags
        self.assertFalse(any(tag in {'form', 'input', 'select'} for tag, attrs in tags))
        self.assertNotIn('action=complete', readonly)
        self.assertIn('&lt;script&gt;', readonly)
        self.assertNotIn('<script>alert(1)</script>', readonly)
        admin = self.pb.render_challenges_panel({}, {'timezone': TZ}, True)
        for text in ['Laufende Challenges (1)', 'Pausieren', 'Duplizieren', 'Beenden', 'Vorlagen-Katalog', 'Probewoche', 'Wochenende', 'Ferienwoche', 'Dauerrotation', 'Vorschau Login-Meldung:', 'Als Vorlage speichern', 'Belohnungs-Katalog']:
            self.assertIn(text, admin)
        fields = {attrs.get('name') for tag, attrs in Elements(admin).tags if tag in {'input', 'select'}}
        self.assertTrue({'target_0', 'duration_days', 'start_local', 'reward_id', 'exclude_ops'} <= fields)
        self.assertNotIn('target_unit', fields)
        # New challenge: the existing "OPs ausschließen" box starts unchecked (OPs take part by default).
        ops_boxes = [attrs for tag, attrs in Elements(admin).tags if tag == 'input' and attrs.get('name') == 'exclude_ops']
        self.assertEqual(len(ops_boxes), 1)
        self.assertNotIn('checked', ops_boxes[0])

    def test_handler_validates_and_preview_does_not_save(self):
        self.act('preview', **self.form(target_0='321'))
        self.assertTrue(self.responses[-1]['valid'])
        self.assertIn('321 m', self.responses[-1]['login_preview'])
        self.assertEqual(machine.load_challenges(self.paths)['challenges'], [])
        self.act('launch', **self.form(target_0='0'))
        self.assertIn('fehlgeschlagen', self.messages[-1][0])
        self.assertEqual(machine.load_challenges(self.paths)['challenges'], [])
        self.act('launch', **self.form())
        self.assertEqual(machine.load_challenges(self.paths)['challenges'][0]['status'], 'active')

    def test_pause_resume_duplicate_end_use_api_without_ui_rcon(self):
        self.pb.rcon_command = lambda *args: self.fail('UI must not grant or announce separately')
        saved = api.submit_form(self.paths, self.form(), 'launch', T0, TZ)
        cid = saved['challenge_id']
        self.act('pause', challenge_id=cid)
        self.assertEqual(machine.get_challenge_raw(self.paths, cid)['status'], 'paused')
        self.act('resume', challenge_id=cid)
        self.assertEqual(machine.get_challenge_raw(self.paths, cid)['status'], 'active')
        self.act('duplicate', challenge_id=cid)
        source = self.messages[-1][1]['edit_challenge']
        self.assertTrue(source.startswith('saved:'))
        self.assertEqual(machine.get_challenge_raw(self.paths, source[6:])['start_mode'], 'manual')
        self.assertIn(source, [entry['id'] for entry in api.saved_templates(self.paths)])
        self.act('launch', **self.form(source))
        self.assertEqual(len(machine.load_challenges(self.paths)['challenges']), 2)
        self.assertEqual(machine.get_challenge_raw(self.paths, source[6:])['status'], 'active')
        self.act('complete', challenge_id=cid)
        self.assertEqual(machine.get_challenge_raw(self.paths, cid)['status'], 'completed')

    def test_export_download_and_save_template_and_package_handlers(self):
        self.handler.wfile = io.BytesIO()
        headers = {}
        self.handler.send_response = lambda code: None
        self.handler.send_header = lambda key, value: headers.update({key: value})
        self.handler.send_no_cache_headers = lambda: None
        self.handler.end_headers = lambda: None
        self.act('export', **self.form())
        self.assertEqual(json.loads(self.handler.wfile.getvalue())['format'], api.EXPORT_FORMAT)
        self.assertIn('attachment', headers['Content-Disposition'])
        self.assertEqual(machine.load_challenges(self.paths)['challenges'], [])
        self.act('save_template', **self.form())
        self.assertEqual(len(api.saved_templates(self.paths)), 1)
        self.act('start_package', package_id='dauerrotation')
        self.assertTrue(api.rotation_status(self.paths)['enabled'])
        self.act('stop_rotation')
        self.assertFalse(api.rotation_status(self.paths)['enabled'])


if __name__ == '__main__':
    unittest.main()

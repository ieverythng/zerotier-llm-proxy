import io
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch

from rich.console import Console
from local_stack import civilian_balanced_deck as client
from local_stack.civilian_deck import RelayDeck
from local_stack.civilian_profiles import BALANCED_PROFILE, CATALOG, read_catalog


class BalancedDeckTests(unittest.TestCase):
    def test_personal_overlay_preserves_every_other_default(self):
        catalog = read_catalog(CATALOG)
        for field in ('profiles', 'presets'):
            catalog[field] = [row for row in catalog[field] if not next(iter(row.values())).startswith('balanced-stock')]
        baseline = deepcopy(catalog)
        deck = RelayDeck(catalog, personal=object())
        self.assertEqual(deck.selection['preset_id'], 'inkling-classic-150k')
        for _ in deck.choices:
            if deck.selection['profile_id']==BALANCED_PROFILE: break
            deck.key('left')
        self.assertEqual(deck.selection['profile_id'], BALANCED_PROFILE)
        self.assertEqual(deck.key('enter'), 'balanced-query')
        for key in ('m', 's', 'a', 'b', 'w', 'y'):
            self.assertIsNone(deck.key(key))
        self.assertEqual(catalog, baseline)

    def test_snapshot_distinguishes_ready_from_stale(self):
        deck = RelayDeck(read_catalog(CATALOG), BALANCED_PROFILE)
        now = datetime.now(timezone.utc)
        def view(at, height):
            target = io.StringIO()
            Console(file=target, width=120, height=height, color_system=None).print(deck.render(120, at, height=height))
            return target.getvalue()
        deck.observe(dict(balanced_ready=True,state='stopped',owned=False,running=False,busy=False,occupied_ports=[]), now)
        for height in (35, 60):
            with self.subTest(height=height):
                ready = view(now, height)
                self.assertLess(ready.index('Served model / current'), ready.index(client.BALANCED_MODEL))
                self.assertLess(ready.index(client.BALANCED_MODEL), ready.index('[Strata]'))
                self.assertNotIn('Separate shared GGUF chain',ready)
                self.assertIn('Verified resident', ready)
                self.assertIn('Verified ready owner', ready)
                self.assertIn('8,192 total tokens / 256 output max', ready)
                self.assertIn('Selected preset: ● LIVE', ready)
                for misleading in ('No model served on this stack', 'one-shot DSH probe', 'Local fit: unknown', 'actively decoding'):
                    self.assertNotIn(misleading, ready)
                stale = view(now + timedelta(seconds=7), height)
                self.assertIn('Owner poll stale · last model withheld', stale)
                self.assertIn('Selected route preview: Balanced · Offline / owner not verified', stale)
                for no_longer_current in ('Verified resident', 'Verified ready owner', '● LIVE', '[Strata]'):
                    self.assertNotIn(no_longer_current, stale)

    def test_readiness_binds_canonical_record_to_exact_listener_without_token(self):
        identity = {'executable': 'fixture', 'created': '11'}
        row = dict(state='ready', model=client.BALANCED_MODEL, port=18441, pid=42, identity=identity,
                   generation='1'*8+'-1111-1111-1111-'+'1'*12, instance='2'*32, expires=110)
        with patch.object(client, '_local_file', return_value=json.dumps(row).encode()) as read, \
             patch.object(client.time, 'time', return_value=100), patch.object(client, 'process_identity', return_value=identity), \
             patch.object(client, 'listener_process', return_value={'pid': 42, 'identity': identity}) as listen:
            self.assertTrue(client.readiness())
            self.assertEqual(read.call_args.args[0].name, 'state.json')
            listen.return_value = {'pid': 43, 'identity': identity}
            self.assertFalse(client.readiness())

    def test_changed_owner_after_connect_blocks_bearer_read_and_request(self):
        with patch.object(client, '_owner', side_effect=['original', 'replacement']), \
             patch.object(client.http.client, 'HTTPConnection') as conn, patch.object(client, '_local_file') as read:
            with self.assertRaises(ValueError):
                client.query('fixture', expected_owner='original')
            read.assert_not_called()
            conn.return_value.request.assert_not_called()
            conn.return_value.close.assert_called_once()

    def test_query_sends_one_fixed_request_and_refuses_changed_generation_after_response(self):
        for identities in (['owner']*4, ['owner']*3+['replacement']):
            with self.subTest(identities=identities), patch.object(client, '_owner', side_effect=identities), \
                 patch.object(client, '_local_file', return_value=b'a'*32), \
                 patch.object(client.http.client, 'HTTPConnection') as factory, patch.object(client.threading, 'Timer'):
                conn = factory.return_value
                response = conn.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps({'model':client.BALANCED_MODEL, 'choices':[{
                    'finish_reason':'stop','message':{'role':'assistant','content':'hello\x1b'}}]}).encode()
                if identities[-1] == 'owner':
                    self.assertEqual(client.query('fixture', expected_owner='owner'), ('hello', 'stop'))
                else:
                    with self.assertRaises(ValueError):
                        client.query('fixture', expected_owner='owner')
                factory.assert_called_once_with('127.0.0.1', 18441, timeout=3)
                conn.request.assert_called_once()
                method, path, raw, headers = conn.request.call_args.args
                self.assertEqual((method, path), ('POST','/v1/chat/completions'))
                self.assertEqual(headers['Authorization'], 'Bearer '+'a'*32)
                self.assertEqual(json.loads(raw)['messages'], [{'role':'user','content':'fixture'}])

    def test_offline_dialog_does_not_read_input(self):
        read = Mock()
        with patch.object(client, '_owner', side_effect=ValueError):
            self.assertIn('offline', client.balanced_dialog(read=read))
        read.assert_not_called()

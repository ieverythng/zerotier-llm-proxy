import io
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from rich.console import Console
from local_stack import civilian_compact_deck as api
from local_stack.civilian_deck import RelayDeck, _recent_compact_failure, poll
from local_stack.civilian_profiles import CATALOG, COMPACT_PROFILE, read_catalog

GEN = 'aaaaaaaa-bbbb-4444-8888-cccccccccccc'
ROOT = Path('fixture')


class CompactDeckTests(unittest.TestCase):
    def test_selectable_without_replacing_saved_default_or_balanced(self):
        if not CATALOG.is_file():
            self.skipTest('Sanitized Civilian catalog not staged.')
        catalog = read_catalog(CATALOG)
        default = RelayDeck(catalog).selection
        deck = RelayDeck(catalog, personal=object())
        self.assertEqual(default, deck.selection)
        self.assertNotIn(COMPACT_PROFILE, [p['profile_id'] for p in catalog['profiles']])
        deck.key('left')
        self.assertEqual(deck.selection['profile_id'], COMPACT_PROFILE)
        self.assertEqual(deck.selection['requested_configuration']['vision_mode'], 'cpu')
        self.assertEqual(deck.key('enter'), 'compact-start')
        self.assertEqual(deck.key('s'), 'compact-stop')
        self.assertTrue(any(p['profile_id']=='balanced-stock' for p in deck.choices))

    def test_actual_compact_ready_banner_and_direct_path_follow_observation(self):
        if not CATALOG.is_file():
            self.skipTest('Sanitized Civilian catalog not staged.')
        deck = RelayDeck(read_catalog(CATALOG),'balanced-stock')
        now = datetime.now(timezone.utc)
        deck.observe({'compact_owner':dict(generation=GEN, **api.LIMITS)},now)
        def view(at):
            target=io.StringIO()
            Console(file=target,width=130,color_system=None).print(deck._path(at,130))
            return target.getvalue()
        screen=view(now)
        self.assertIn('195,584 total / 175,000 input / 20,000 output',screen)
        self.assertIn('[API :18441] → [Strata]',screen)
        self.assertNotIn('LiteLLM',screen)
        self.assertNotIn('175,000 input',view(now+timedelta(seconds=7)))

    def test_live_compact_jump_is_preview_only_and_conflict_with_balanced_fails_closed(self):
        if not CATALOG.is_file():
            self.skipTest('Sanitized Civilian catalog not staged.')
        deck = RelayDeck(read_catalog(CATALOG), 'balanced-stock')
        now = datetime.now(timezone.utc)
        status = {'compact_owner':dict(generation=GEN, **api.LIMITS)}
        deck.observe(status,now)
        self.assertEqual(deck.selection['profile_id'],'balanced-stock')
        self.assertIsNone(deck.key('l',now))
        self.assertEqual(deck.selection['profile_id'],'watson')
        self.assertEqual(deck.selection['preset_id'],'compact-stock-managed')
        self.assertIn('Nothing was changed',deck.notice)
        screen = io.StringIO()
        Console(file=screen,width=120,color_system=None).print(deck.render(120,now))
        self.assertIn('Served model / current',screen.getvalue())
        self.assertIn('Selected preset: ● LIVE',screen.getvalue())
        deck.observe({**status,'balanced_ready':True},now)
        view = io.StringIO()
        Console(file=view,width=120,color_system=None).print(deck._path(now,120))
        self.assertIn('Conflicting owner receipts on :18441',view.getvalue())
        self.assertNotIn('Verified resident',view.getvalue())
        self.assertNotIn('[API :18441]',view.getvalue())

    def test_two_independently_verified_endpoints_stay_visible_at_40_by_16(self):
        if not CATALOG.is_file():
            self.skipTest('Sanitized Civilian catalog not staged.')
        deck = RelayDeck(read_catalog(CATALOG), 'balanced-stock')
        now = datetime.now(timezone.utc)
        status = {'compact_owner':dict(generation=GEN, **api.LIMITS), 'generation':GEN,
                  'owned':True, 'running':True, 'state':'running',
                  'gateway_status':{'supervisor_generation':GEN, 'model_ready':True,
                                    'active_model':'inkling2-mini-long','context':150016}}
        deck.observe(status,now)
        output = io.StringIO()
        Console(file=output,width=40,height=16,color_system=None).print(deck.render(40,now,16))
        text = output.getvalue()
        self.assertIn('qwen4-compact-stock',text)
        self.assertIn('inkling2-mini-long',text)
        self.assertIn('G graphs',text.splitlines()[-1])
        self.assertLessEqual(len(text.splitlines()),16)

    def test_poll_reads_unverified_listener_without_adopting_it(self):
        lifecycle = SimpleNamespace(runtime_root=ROOT, status=lambda: {'state':'stopped'})
        with patch.object(api,'observation',return_value=None), \
             patch('local_stack.civilian_balanced_deck.observation',return_value=(False,None)), \
             patch('local_stack.runtime.listener_process',return_value={'pid':44,'identity':{'exe':'private'}}) as listener:
            status, _, _ = poll(lifecycle,sample_memory=False)
        listener.assert_called_once_with(18441)
        self.assertIs(status['direct_listener_unverified'],True)
        self.assertIsNone(status['compact_owner'])
        self.assertNotIn('pid',status)

    def test_recent_failed_receipt_is_historical_and_never_renders_raw_reason(self):
        now = datetime.now(timezone.utc)
        record = dict(state='failed', phase='model', reason='do-not-render', route='direct_native',
                      model=api.COMPACT_MODEL, total_context=api.LIMITS['context'], port=18441, pid=44,
                      identity={'created':'1'}, generation=GEN, max_input_tokens=175000,max_output_tokens=20000)
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            path = root/'.runtime/local-compact-owner/state.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(record),encoding='utf-8')
            at = now.timestamp()-30
            os.utime(path, (at,at))
            failure = _recent_compact_failure(root,now)
            self.assertEqual(failure[0],'model')
            self.assertIsNone(_recent_compact_failure(root,now+timedelta(minutes=11)))
            path.write_text(json.dumps({**record,'phase':'injected'}),encoding='utf-8')
            os.utime(path, (at,at))
            self.assertIsNone(_recent_compact_failure(root,now))
        deck = RelayDeck(read_catalog(CATALOG),COMPACT_PROFILE)
        deck.observe({'compact_failure':failure},now)
        view = io.StringIO()
        Console(file=view,width=120,color_system=None).print(deck._path(now,120))
        self.assertIn('Last Compact attempt failed',view.getvalue())
        self.assertIn('cause unverified',view.getvalue())
        self.assertNotIn('do-not-render',view.getvalue())
        self.assertNotIn('Verified resident',view.getvalue())

    def test_observation_checks_exact_owner_and_capacities(self):
        identity={'created':'1','executable':'fixture'}
        record=dict(state='ready',model=api.COMPACT_MODEL,port=18441,pid=44,identity=identity,
                    generation=GEN,expires=10900,total_context=195584,max_input_tokens=175000,
                    max_output_tokens=20000,route='direct_native',instance='1'*32)
        with patch.object(api,'_local_file',side_effect=lambda *a:json.dumps(record).encode()), \
             patch.object(api.time,'time',return_value=100), patch.object(api,'process_identity',return_value=identity), \
             patch.object(api,'listener_process',return_value=dict(pid=44,identity=identity)):
            self.assertEqual(api.observation(ROOT),dict(generation=GEN,**api.LIMITS))
            record['max_input_tokens']=174999
            self.assertIsNone(api.observation(ROOT))

    def test_stop_pins_generation_and_refuses_replacement(self):
        life=SimpleNamespace(runtime_root=ROOT)
        with patch.object(api,'observation',return_value={'generation':'ffffffff-bbbb-4444-8888-cccccccccccc'}), \
             patch.object(api.subprocess,'run') as invoke:
            with self.assertRaises(RuntimeError): api.control(life,'stop',generation=GEN)
            invoke.assert_not_called()
        with patch.object(api,'observation',side_effect=[{'generation':GEN},None]), \
             patch.object(api,'listener_process',return_value=None), patch.object(Path,'is_file',return_value=True), \
             patch.object(api.subprocess,'run',return_value=Mock(returncode=0)) as invoke:
            self.assertIsNone(api.control(life,'stop',generation=GEN))
            self.assertEqual(invoke.call_args.args[0][-3:],['stop','--generation',GEN])

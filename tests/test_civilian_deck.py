import io
import unittest
from datetime import datetime, timedelta, timezone

from local_stack.civilian_profiles import CATALOG, read_json
from local_stack.civilian_deck import RelayDeck
from rich.console import Console


class RelayDeckScreen(unittest.TestCase):
    now = datetime(2026, 12, 6, 2, tzinfo=timezone.utc)

    def setUp(self):
        self.deck = RelayDeck(read_json(CATALOG), profile='qwen4')
        at = self.now.isoformat()
        self.flow = {'generation':'gen-a', 'observed_at':at, 'route':'headroom_litellm',
                     'backend':{'epoch':'backend-a', 'state':'idle', 'observed_at':at, 'stale':False,
                                'source':'authenticated_metrics','generated_tokens_total':2409}}
        self.status = {'state':'running', 'owned':True, 'running':True, 'generation':'gen-a', 'busy':False,
                       'gateway_status':{'supervisor_generation':'gen-a', 'active_model':'inkling2-mini-v31',
                                         'model_ready':True, 'context':150016, 'request_flow':self.flow}}

    def screen(self, now=None, *, width=120, height=None):
        stream = io.StringIO(); console = Console(file=stream, width=width, height=height, color_system=None)
        console.print(self.deck.render(width, now or self.now, height))
        return stream.getvalue()

    def test_selecting_strata_never_relabels_live_llama_metrics_or_routes(self):
        self.deck.observe(self.status, self.now)
        self.deck.key('down'); self.deck.key('up')
        text = self.screen()
        self.assertIn('Qwen4 Daily', text)
        self.assertIn('Parameters: context 100,352 tokens',text)
        self.assertNotIn('100,352 positions',text)
        self.assertLess(text.index('Served model'), text.index('inkling2-mini-v31'))
        self.assertLess(text.index('inkling2-mini-v31'),text.index('Selected route preview'))
        self.assertIn('Verified resident',text)
        self.assertIn('llama.cpp process', text)
        self.assertIn('2,409', text)
        self.assertIn('Selected route preview: Compact stdio',text)
        self.assertNotIn('[Strata',text)  # picker must never displace actual llama.cpp route
        self.assertIn('Headroom', text)
        self.assertIn('preview only', text)

    def test_wide_layout_labels_memory_in_gib_not_percentages(self):
        self.deck.observe({}, self.now, system_sample=(self.now, {'total_vram_mib':16384,'free_vram_mib':1024,
            'total_ram_gib':16,'available_ram_gib':2,'cpu_utilization_percent':25,'gpu_utilization_percent':44}))
        text = self.screen()
        for label in ('4 GiB/div', '25%/div', '2.00 GiB free', '1.00 GiB free'):
            self.assertIn(label, text)

    def test_expired_or_mismatched_generation_hides_resident_and_backend(self):
        self.deck.observe(self.status, self.now)
        text = self.screen(self.now + timedelta(seconds=7))
        self.assertNotIn('2,409', text)
        self.assertNotIn('inkling2-mini-v31', text)
        self.assertIn('Unknown',text)
        self.status['generation'] = 'another-generation'
        self.deck.observe(self.status, self.now)
        self.assertNotIn('Headroom', self.screen())

    def test_live_jump_requires_exact_alias_and_context_without_load(self):
        gw = self.status['gateway_status']
        gw.update(active_model='inkling2-mini-long', context=150016)
        self.deck = RelayDeck(read_json(CATALOG),preset='compact-stock-managed')
        self.deck.observe(self.status,self.now)
        self.assertEqual(self.deck.selection['preset_id'], 'compact-stock-managed')
        live_rows = [line for line in self.screen().splitlines() if '● LIVE' in line]
        self.assertEqual(len(live_rows), 1)
        self.assertIn('Inkling Classic', live_rows[0])
        self.assertIsNone(self.deck.key('l',self.now))
        self.assertEqual(self.deck.selection['preset_id'], 'inkling-classic-150k')
        self.assertIn('Selected preset: ● LIVE',self.screen())
        self.assertIn('Nothing was changed',self.deck.notice)
        self.assertIsNone(self.deck.pending)
        gw['context'] = 99999
        self.deck.observe(self.status,self.now)
        self.assertNotIn('● LIVE',self.screen())
        self.assertIsNone(self.deck.key('l',self.now))
        self.assertIn('No catalog preset matches',self.deck.notice)

    def test_owner_without_verified_readiness_does_not_get_live_mark(self):
        gw = self.status['gateway_status']
        for readiness in (None, False, 'true'):
            with self.subTest(readiness=readiness):
                gw.pop('model_ready',None)
                if readiness is not None:
                    gw['model_ready'] = readiness
                self.deck.observe(self.status,self.now)
                screen = self.screen()
                self.assertIn('model readiness unverified',screen)
                self.assertIn('llama.cpp process',screen)  # independently observed, not a model identity
                self.assertNotIn('inkling2-mini-v31',screen)
                self.assertNotIn('● LIVE',screen)
                self.assertIsNone(self.deck.key('l',self.now))
                self.assertEqual(self.deck.selection['preset_id'],'qwen4-daily')
        gw.update(active_model=None, model_ready=False)
        self.deck.observe(self.status,self.now)
        self.assertIn('Shared gateway online · no ready resident reported',self.screen())

    def test_offline_stale_and_gpu_without_owner_are_distinct(self):
        stopped = dict(state='stopped',owned=False,running=False,busy=False,occupied_ports=[])
        self.deck.observe(stopped,self.now)
        self.assertIn('Shared stack offline',self.screen())
        self.deck.observe({**stopped, 'direct_listener_unverified':True},self.now)
        self.assertIn('Listener on :18441 · Direct ownership unverified',self.screen())
        self.assertNotIn('Shared stack offline',self.screen())
        self.deck.observe(self.status,self.now)
        later = self.now + timedelta(seconds=7)
        self.deck.observe_host((later, {'gpu_utilization_percent':75}),later)
        text = self.screen(later)
        self.assertIn('Owner poll stale',text)
        self.assertIn('GPU 75% busy · host only; model owner unverified',text)
        self.assertNotIn('inkling2-mini-v31',text)
        self.assertNotIn('● LIVE',text)
        self.assertIsNone(self.deck.key('l',later))
        self.assertEqual(self.deck.selection['preset_id'],'qwen4-daily')
        self.assertEqual(self.deck.poll_started,self.now)
        self.assertNotIn('75% busy',self.screen(later+timedelta(seconds=3)))

    def test_narrow_actual_model_and_graph_key_survive_selected_preview(self):
        self.deck.observe(self.status,self.now)
        for width, height in ((40,16),(62,20),(90,24)):
            with self.subTest(width=width,height=height):
                text = self.screen(width=width,height=height)
                self.assertIn('inkling2-mini-v31',text)
                self.assertIn('Selected preset: Qwen4 Daily',text)
                self.assertIn('G graphs',text.splitlines()[-1])
                self.assertLessEqual(len(text.splitlines()),height)

    def test_only_confirmed_fresh_stopped_host_can_enter_private_console(self):
        stopped = dict(state='stopped',owned=False,running=False,busy=False,occupied_ports=[])
        sample = self.now, {'available_ram_gib':5,'free_vram_mib':15000}
        self.deck.observe(stopped,self.now,system_sample=sample)
        self.assertIsNone(self.deck.key('y',self.now))
        self.assertIsNone(self.deck.key('enter',self.now))
        self.assertIn('Y confirm',self.screen())
        self.assertTrue(self.deck.key('y',self.now).startswith('watson.confirmation:'))
        self.assertIsNone(self.deck.key('y',self.now))
        self.deck.key('enter',self.now);self.deck.key('down',self.now)
        self.assertIsNone(self.deck.key('y',self.now))
        self.deck.key('up',self.now);self.deck.key('enter',self.now)
        self.assertIsNone(self.deck.key('y',self.now+timedelta(seconds=3)))
        self.deck.key('enter',self.now)
        self.deck.observe(self.status,self.now)
        self.assertIsNone(self.deck.key('y',self.now))
        self.assertIn('not verified stopped',self.screen())

    def test_detached_request_requires_its_own_confirmation_and_n_always_cancels(self):
        stopped = dict(state='stopped',owned=False,running=False,busy=False,occupied_ports=[])
        self.deck.observe(stopped,self.now,system_sample=(self.now,{'available_ram_gib':5,'free_vram_mib':15000}))
        self.assertIsNone(self.deck.key('w',self.now));self.assertIn('fixed DSH checks',self.deck.notice)
        self.assertIsNone(self.deck.key('n',self.now));self.assertIsNone(self.deck.key('y',self.now))
        self.deck.key('w',self.now);self.assertTrue(self.deck.key('y',self.now).startswith('watson.background-check:'))
        self.deck.key('right',self.now);self.deck.key('w',self.now);self.assertIsNone(self.deck.pending)
        self.assertNotIn('Y confirm',self.deck.notice)

    def test_switch_key_opens_only_a_preview_for_a_fresh_idle_source(self):
        self.deck.observe(self.status,self.now)
        self.assertTrue(self.deck.key('s',self.now).startswith('watson.switch-preview:'))
        self.assertIsNone(self.deck.pending);self.assertIsNone(self.deck.key('y',self.now))
        self.assertIsNone(self.deck.key('s',self.now+timedelta(seconds=30)))
        self.deck.observe({**self.status,'busy':True},self.now)
        self.assertIsNone(self.deck.key('s',self.now))

    def test_onboard_confirms_separate_depth_plan_and_history_toggle_cancels(self):
        from unittest.mock import Mock
        stopped=dict(state='stopped',owned=False,running=False,busy=False,occupied_ports=[])
        self.deck.observe(stopped,self.now,system_sample=(self.now,{'available_ram_gib':5,'free_vram_mib':15000}))
        self.deck.key('a',self.now);self.assertIn('90320',self.deck.notice)
        self.assertTrue(self.deck.key('y',self.now).startswith('watson.onboard-fit:'))
        self.deck.key('b',self.now);self.assertTrue(self.deck.key('y',self.now).startswith('watson.onboard-exact:'))
        self.deck.key('a',self.now);store=Mock();store.recent_native.return_value=[]
        self.deck.show_history(store);self.assertIn('No native text receipts',self.screen())
        self.assertIsNone(self.deck.key('y',self.now));self.deck.show_history(store);self.assertIsNone(self.deck.evidence_rows)

    def test_inkling_opens_original_controls_only_as_navigation(self):
        self.deck = RelayDeck(read_json(CATALOG))
        self.deck.observe(self.status,self.now)
        self.assertIn('[Gateway] → [Headroom] → [LiteLLM] → [llama.cpp]',self.screen())
        self.assertEqual(self.deck.key('enter',self.now),'open-shared-controls')
        self.assertIsNone(self.deck.pending);self.assertIsNone(self.deck.key('y',self.now))
        self.assertIsNone(self.deck.key('enter',self.now+timedelta(seconds=30)))
        self.deck.selection['preferences']['criteria']['decode']='require'
        self.assertIsNone(self.deck.key('enter',self.now));self.assertIn('No action taken',self.deck.notice)

    def test_profile_navigation_resets_to_its_own_default_and_excludes_repo_profiles(self):
        self.deck = RelayDeck(read_json(CATALOG))
        self.deck.key('down')
        self.deck.key('right')
        self.assertEqual(self.deck.selection['preset_id'], 'compact-vision')
        for profile, preset in [('inkling-classic','inkling-classic-150k'),('inkling-v31','inkling-long'),('qwen4','qwen4-daily'),('balanced-stock','balanced-stock-8k'),('compact-stock','compact-stock-managed'),('watson','inkling-classic-150k')]:
            self.deck.key('right')
            self.assertEqual((self.deck.selection['profile_id'],self.deck.selection['preset_id']),(profile,preset))
        self.assertEqual(self.deck.selection['preset_id'], 'inkling-classic-150k')

    def test_classic_context_editor_is_preview_only_and_live_jump_matches_wide_context(self):
        self.deck = RelayDeck(read_json(CATALOG))
        self.status['gateway_status'].update(active_model='inkling2-mini-long',context=200192)
        self.deck.observe(self.status,self.now)
        default = self.deck.selection['configuration_id']
        for key in ('c',*'200,192','enter'):
            self.assertIsNone(self.deck.key(key,self.now))
        self.assertEqual(self.deck.selection['requested_configuration']['context_positions'],200192)
        self.assertNotEqual(self.deck.selection['configuration_id'],default)
        for key in ('c',*'150016','enter'):
            self.assertIsNone(self.deck.key(key,self.now))
        self.assertEqual(self.deck.selection['configuration_id'],default)
        self.assertIsNone(self.deck.key('l',self.now))
        self.assertEqual(self.deck.selection['preset_id'],'inkling-classic-150k')
        self.assertEqual(self.deck.selection['requested_configuration']['context_positions'],200192)
        self.assertEqual(self.deck.key('enter',self.now),'open-shared-controls')
        self.deck.key('down',self.now)
        self.assertEqual(self.deck.selection['preset_id'],'compact-stock-managed')
        self.deck.key('c',self.now)
        self.assertEqual(self.deck.selection['requested_configuration']['context_positions'],195584)
        self.assertIn('No alternate context',self.deck.notice)

    def test_context_input_rejects_inexact_values_and_preserves_accepted_preview(self):
        for profile,value,bad in [('inkling-classic','175104','175105'),('inkling-v31','131072','131071')]:
            self.deck=RelayDeck(read_json(CATALOG),profile)
            for key in ('c',*value,'enter'):
                self.assertIsNone(self.deck.key(key,self.now))
            saved=self.deck.selection
            self.assertEqual(saved['requested_configuration']['context_positions'],int(value))
            for raw in ('',bad,'1500000','100','12,34','0','100001'):
                for key in ('c',*raw,'enter'):
                    self.assertIsNone(self.deck.key(key,self.now))
                self.assertEqual(self.deck.selection,saved)
            self.deck.key('c',self.now)
            self.assertIn('context',self.screen(width=40,height=16).lower())
            self.deck.key('escape',self.now);self.assertEqual(self.deck.selection,saved)

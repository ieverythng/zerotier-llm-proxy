"""Synthetic Deck fixtures: no endpoints, real owner checks, GPU, tools or processes."""
from copy import deepcopy
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from rich.console import Console
from local_stack.civilian_deck import RelayDeck, _poly_load, _poly_source, last_resort_target, show
from local_stack.civilian_profiles import CATALOG, POLY_BACKEND, POLY_CONTEXT, POLY_MODEL, POLY_OUTPUT, preview, read_catalog

ROOT = Path(__file__).resolve().parents[1]  # path spelling only; no owner files read
GEN = 'a' * 48
ROW = {'id':POLY_MODEL, 'backend_kind':POLY_BACKEND, 'context':POLY_CONTEXT,
       'max_output_tokens':POLY_OUTPUT, 'input':['text','image']}
EMPTY = {'generation':GEN,'model':None,'context':None,'instance':None,'direct':False}
READY = {**EMPTY,'model':POLY_MODEL,'context':POLY_CONTEXT,'instance':'b' * 64}


def owner(*, ready=False, busy=False):
    g = {'supervisor_generation':GEN,'admission_state':'open','models':[deepcopy(ROW)],
         'active_model':POLY_MODEL if ready else None,'context':POLY_CONTEXT if ready else None,
         'model_ready':ready,'busy':busy}
    return {'state':'running','running':True,'owned':True,'busy':busy,'generation':GEN,
            'direct':False,'registry_path':str(ROOT/'config/models.json'),'gateway_status':g}


def fake_life(status, source=None):
    return SimpleNamespace(runtime_root=ROOT, registry_path=ROOT/'config/models.json', state_dir=ROOT/'.runtime/local-stack',
        status=Mock(return_value=status), port_probe=Mock(return_value=False),
        client=SimpleNamespace(base_url='http://127.0.0.1:4141',
            managed_swap_source=Mock(return_value=deepcopy(EMPTY if source is None else source)), load_fresh=Mock(),
            load=Mock(side_effect=AssertionError('unguarded Load called')), stop_stack=Mock(side_effect=AssertionError('stop called'))),
        start_fresh=Mock(side_effect=AssertionError('start called')))


class PolyDeckTests(unittest.TestCase):
    def setUp(self):
        self.catalog = read_catalog(CATALOG)
        self.deck = RelayDeck(self.catalog, 'watson', POLY_MODEL)
        self.now = datetime.now(timezone.utc)
        self.listener = patch('local_stack.runtime.listener_process',return_value=None).start()
        self.addCleanup(patch.stopall)

    def test_only_opt_in_watson_preset_and_no_masquerade(self):
        self.assertEqual(preview(self.catalog, 'testing')['preset_id'],'compact-vision')
        self.assertEqual(preview(self.catalog, 'watson')['preset_id'],'inkling-classic-150k')
        self.assertEqual(preview(self.catalog, 'watson', POLY_MODEL)['selection'],'explicit')
        self.assertEqual(self.deck.profile['preset_ids'], [POLY_MODEL,'inkling-classic-150k','compact-stock-managed'])
        self.assertEqual(self.deck.presets[POLY_MODEL]['title'],'Inkling Unbound Fast · PolyStrata')
        with self.assertRaises(ValueError):
            preview(self.catalog, 'testing', POLY_MODEL)
        for profile in ('testing','watson'):
            catalog=deepcopy(self.catalog)
            row=next(p for p in catalog['profiles'] if p['profile_id']==profile)
            if profile=='watson':
                row['default_preset_id']=POLY_MODEL
            else:
                row['preset_ids'].append(POLY_MODEL)
            with self.assertRaisesRegex(ValueError,'nondefault Watson'):
                preview(catalog,profile)
        for k,v in (('backend_kind','llama.cpp'),('registered_model_ref','inkling2-mini-long'),
                    ('context_positions',200192),('output_ceiling',10001),('vision_mode','gpu'),
                    ('runtime_settings',{'argv':'arbitrary'}),('decoding',{'seed':1})):
            with self.subTest(field=k):
                catalog=deepcopy(self.catalog)
                next(p for p in catalog['presets'] if p['preset_id']==POLY_MODEL)[k]=v
                with self.assertRaisesRegex(ValueError,'exact Unbound Fast'):
                    preview(catalog,'watson',POLY_MODEL)

    def test_enter_requires_live_exact_advertisement_and_builtin_catalog(self):
        for update in (lambda s:s.update(owned=False), lambda s:s.update(direct=True), lambda s:s.update(balanced_ready=True),
                       lambda s:s['gateway_status'].update(supervisor_generation='c' * 48),
                       lambda s:s['gateway_status'].update(admission_state='stopping'),
                       lambda s:s['gateway_status']['models'][0].update(backend_kind='llama.cpp'),
                       lambda s:s['gateway_status']['models'][0].update(input=['text']),
                       lambda s:s['gateway_status']['models'][0].update(context=150016.0),
                       lambda s:s['gateway_status']['models'].append(deepcopy(ROW))):
            state=owner(); update(state)
            self.deck.observe(state,self.now)
            self.assertIsNone(self.deck.key('enter',self.now))
        state=owner(); state['models']=[ROW]; state['gateway_status'].pop('models')
        self.deck.observe(state,self.now)
        self.assertIsNone(self.deck.key('enter',self.now))
        self.deck.observe(owner(),self.now)
        self.assertEqual(self.deck.key('enter',self.now),'poly-review-load')
        self.assertIsNone(self.deck.key('enter',self.now+timedelta(seconds=7)))
        self.assertIsNone(self.deck.key('s',self.now))
        self.deck.catalog_path=ROOT/'alternate.json'
        self.assertIsNone(self.deck.key('enter',self.now))

    def test_managed_route_and_counters_require_a_matching_fresh_generation(self):
        state = owner(ready=True)
        flow = {'generation':GEN,'route':'headroom_litellm','observed_at':self.now.isoformat(),
                'nodes':{'gateway':{'state':'idle','source':'observed'}},
                'backend':{'epoch':'current','source':'authenticated_metrics','stale':False,
                           'observed_at':self.now.isoformat(),'state':'idle','generated_tokens_total':53}}
        state['gateway_status']['request_flow'] = flow
        def display():
            self.deck.observe(state,self.now)
            stream=StringIO(); Console(file=stream, width=120, color_system=None).print(self.deck._path(self.now,120))
            return stream.getvalue()
        text=display()
        self.assertIn('[Gateway] → [Headroom] → [LiteLLM] → [PolyStrata]', text)
        self.assertIn('PolyStrata process · idle · 53 tokens total',text)
        self.assertNotIn('llama.cpp',text)
        flow['generation']='c'*48
        text=display()
        self.assertNotIn('[Headroom]',text)
        self.assertNotIn('tokens total',text)

    def test_real_model_label_only_for_fresh_exact_verified_resident(self):
        self.deck.observe(owner(ready=True,busy=True),self.now)
        serving=self.deck._serving(self.now)
        self.assertEqual([(r.model_id,r.backend,r.max_output,r.activity) for r in serving.models],
                         [(POLY_MODEL,POLY_BACKEND,10000,'busy')])
        stream=StringIO(); Console(file=stream, width=120, color_system=None).print(self.deck._path(self.now,120))
        self.assertIn('[Gateway] → [PolyStrata]',stream.getvalue())
        self.assertNotIn('llama.cpp',stream.getvalue())
        self.assertFalse(self.deck._serving(self.now+timedelta(seconds=7)).models)
        mismatch=owner(ready=True); mismatch['gateway_status']['models'][0]['backend_kind']='llama.cpp'
        self.deck.observe(mismatch,self.now)
        self.assertFalse(self.deck._serving(self.now).models)
        stream=StringIO(); Console(file=stream, width=120, color_system=None).print(self.deck._path(self.now,120))
        self.assertNotIn('llama.cpp',stream.getvalue())
        mismatch['gateway_status']['override']={'available':True,'active_request_id':'req-9','abort_unloads_native':True}
        self.assertIsNone(last_resort_target(mismatch,'abort'))

    def test_source_refuses_other_resident_busy_conflict_and_unknown(self):
        classic=owner(ready=True); classic['gateway_status']['active_model']='inkling2-mini-long'
        for life in (fake_life(classic,{**READY,'model':'inkling2-mini-long'}),fake_life(owner(busy=True)),
                     fake_life(owner(),{**EMPTY,'generation':'c'*48}),fake_life({'state':'stopped'})):
            with self.assertRaises(RuntimeError):
                _poly_source(life)
            life.client.load_fresh.assert_not_called()
        life=fake_life(owner()); self.listener.return_value={'pid':2}
        with self.assertRaisesRegex(RuntimeError,'exclusive gateway'):
            _poly_source(life)
        life.client.managed_swap_source.assert_not_called()

    def test_source_bound_load_once_and_verifies_new_resident(self):
        life=fake_life(owner())
        def load(*_):
            life.status.return_value=owner(ready=True)
            life.client.managed_swap_source.return_value=READY
        life.client.load_fresh.side_effect=load
        reviewed=_poly_source(life)
        self.assertIn('ready',_poly_load(life,reviewed))
        life.client.load_fresh.assert_called_once_with(POLY_MODEL,POLY_CONTEXT,GEN)
        self.assertEqual(_poly_source(life),READY)
        with self.assertRaisesRegex(RuntimeError,'changed'):
            _poly_load(life,reviewed)
        self.assertEqual(life.client.load_fresh.call_count,1)

    def test_not_verified_after_load_is_not_replayed_or_fallback(self):
        life=fake_life(owner())
        with self.assertRaisesRegex(RuntimeError,'not verified'):
            _poly_load(life,_poly_source(life))
        life.client.load_fresh.assert_called_once_with(POLY_MODEL,POLY_CONTEXT,GEN)
        life.client.load.assert_not_called(); life.start_fresh.assert_not_called(); life.client.stop_stack.assert_not_called()

    def terminal(self, keys, answer, life):
        self.deck.observe(life.status(), datetime.now(timezone.utc))
        keyboard=SimpleNamespace(read=lambda:next(keys),cooked=nullcontext)
        console=Mock(is_terminal=True,size=SimpleNamespace(width=120,height=28))
        with ExitStack() as context:
            for k,v in (('local_stack.civilian_deck.sys.stdin',SimpleNamespace(isatty=lambda:True)),
                        ('local_stack.civilian_deck.poll',lambda *a,**kw:(life.status(),datetime.now(timezone.utc),None)),
                        ('local_stack.tui.KeyReader',lambda:nullcontext(keyboard)),
                        ('local_stack.civilian_telemetry.HostFeed',lambda:nullcontext(SimpleNamespace(drain=tuple))),
                        ('rich.live.Live',lambda **kw:nullcontext(Mock())), ('builtins.input',answer)):
                context.enter_context(patch(k,v))
            show(self.deck,life,console)

    def test_keyboard_cancellation_and_already_serving_are_observations(self):
        life=fake_life(owner()); answer=Mock(return_value='y')  # exact LOAD required
        self.terminal(iter(['enter','q']),answer,life)
        answer.assert_called_once(); life.client.load_fresh.assert_not_called()
        life=fake_life(owner(ready=True),READY); answer=Mock()
        self.terminal(iter(['enter','q']),answer,life)
        answer.assert_not_called(); life.client.load_fresh.assert_not_called()

    def test_keyboard_exact_confirmation_dispatches_once_off_ui_thread(self):
        life=fake_life(owner()); ui_thread=threading.get_ident(); called=[]; done=threading.Event()
        def load(*_):
            called.append(threading.get_ident())
            life.status.return_value=owner(ready=True)
            life.client.managed_swap_source.return_value=READY
            done.set()
        def keys():
            yield 'enter'
            self.assertTrue(done.wait(2),'Load was not dispatched')
            yield 'q'
        def answer(_):
            self.assertFalse(done.is_set()); return 'LOAD'
        life.client.load_fresh.side_effect=load
        self.terminal(keys(),answer,life)
        life.client.load_fresh.assert_called_once_with(POLY_MODEL,POLY_CONTEXT,GEN)
        self.assertEqual(len(called),1); self.assertNotEqual(called[0],ui_thread)


if __name__ == '__main__':
    unittest.main()

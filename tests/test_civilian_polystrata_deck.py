"""Synthetic Deck fixtures: no endpoints, real owner checks, GPU, tools or processes."""
from copy import deepcopy
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import threading
import unittest
from unittest.mock import Mock, patch

from rich.console import Console
from local_stack.civilian_deck import CLASSIC_MODEL, RelayDeck, _poly_load, _poly_source, last_resort_target, show
from local_stack.civilian_personal import PersonalCatalog, revise
from local_stack.civilian_profiles import CATALOG, POLY_BACKEND, POLY_CONTEXT, POLY_MODEL, POLY_OUTPUT, preview, read_catalog

ROOT = Path(__file__).resolve().parents[1]  # path spelling only; no owner files read
GEN = 'a' * 48
ROW = {'id':POLY_MODEL, 'backend_kind':POLY_BACKEND, 'context':POLY_CONTEXT,
       'max_output_tokens':POLY_OUTPUT, 'input':['text','image']}
EMPTY = {'generation':GEN,'model':None,'context':None,'instance':None,'direct':False}
READY = {**EMPTY,'model':POLY_MODEL,'context':POLY_CONTEXT,'instance':'b' * 64}
CLASSIC = {**READY,'model':CLASSIC_MODEL,'instance':'c' * 64}


def owner(*, ready=False, busy=False):
    g = {'supervisor_generation':GEN,'admission_state':'open','models':[deepcopy(ROW)],
         'active_model':POLY_MODEL if ready else None,'context':POLY_CONTEXT if ready else None,
         'model_ready':ready,'busy':busy}
    return {'state':'running','running':True,'owned':True,'busy':busy,'generation':GEN,
            'direct':False,'registry_path':str(ROOT/'config/models.json'),'gateway_status':g}


def pair(source):
    state=owner(ready=True)
    gateway=state['gateway_status']
    gateway.update(inkling_transition=1,active_model=source['model'])
    gateway['models'].append(dict(id=CLASSIC_MODEL,context=POLY_CONTEXT,context_verified=True,max_output_tokens=POLY_OUTPUT))
    return state


def controlled(source=READY, request=None):
    state = pair(source) if source['model'] else owner()
    gw = state['gateway_status']
    epoch = 'c'*16 if source['model'] else None
    active = [dict(id=request,kind='inference',model=source['model'],worker_epoch=epoch)] if request else []
    counters = dict(ingress=len(active),active=len(active),completed=0,failed=0,rejected=0,cancelled=0)
    gw.update(resident_epoch=epoch, busy=bool(active), operation='inference' if active else None,
              request_flow=dict(generation=GEN,route='headroom_litellm',active=active,counters=counters),
              override=dict(available=True,abort_unloads_native=True,active_request_id=request))
    state.update(gw)
    return state


def fake_life(status, source=None):
    return SimpleNamespace(runtime_root=ROOT, registry_path=ROOT/'config/models.json', state_dir=ROOT/'.runtime/local-stack',
        status=Mock(return_value=status), port_probe=Mock(return_value=False),
        client=SimpleNamespace(base_url='http://127.0.0.1:4141',
            managed_swap_source=Mock(return_value=deepcopy(EMPTY if source is None else source)), load_fresh=Mock(),inkling_transition=Mock(),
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

    def test_personal_seed_and_saved_preferences_use_same_review_without_writes(self):
        with TemporaryDirectory() as tmp:
            store=PersonalCatalog(tmp)
            for saved in (False, True):
                if saved:
                    prefs=deepcopy(self.deck.profile['preferences'])
                    prefs['priority_order'].reverse()
                    draft=revise(self.catalog,'watson',POLY_MODEL,preferences=prefs)
                    store.save(CATALOG,self.catalog,draft,profile='watson')
                path=store.latest()
                deck=RelayDeck(read_catalog(path),'watson',POLY_MODEL,catalog_path=path,personal=store)
                deck.observe(owner(),self.now)
                self.assertIn('Enter review Load',deck._actions(deck._serving(self.now),now=self.now))
                self.assertEqual(deck.key('enter',self.now),'poly-review-load',str(deck.notice))
                self.assertEqual(store.latest(),path)
                self.assertEqual(read_catalog(path),deck.catalog)
                self.assertIsNone(deck.key('enter',self.now+timedelta(seconds=7)))
                self.assertIsNone(deck.key('s',self.now))

    def test_untrusted_or_renamed_personal_presets_never_offer_load(self):
        with TemporaryDirectory() as tmp:
            store=PersonalCatalog(tmp)
            renamed=deepcopy(self.catalog)
            next(r for r in renamed['presets'] if r['preset_id']==POLY_MODEL)['title']='Other model'
            path=store.save(CATALOG,self.catalog,renamed,profile='watson')
            for data,source,personal in [(renamed,path,store),(self.catalog,path,None),
                                         (self.catalog,Path(tmp)/'other.json',store)]:
                deck=RelayDeck(data,'watson',POLY_MODEL,catalog_path=source,personal=personal)
                deck.observe(owner(),self.now)
                self.assertIsNone(deck.key('enter',self.now))
                self.assertNotIn('Enter review Load',deck._actions(deck._serving(self.now),now=self.now))

    def test_personal_keyboard_requires_literal_load_and_never_swaps(self):
        with TemporaryDirectory() as tmp:
            self.deck=RelayDeck(self.catalog,'watson',POLY_MODEL,personal=PersonalCatalog(tmp))
            life=fake_life(owner()); answer=Mock(return_value='y')
            self.terminal(iter(['enter','q']),answer,life)
            answer.assert_called_once(); life.client.load_fresh.assert_not_called()
            life=fake_life(owner(ready=True),READY); answer=Mock(return_value='LOAD')
            self.terminal(iter(['enter','q']),answer,life)
            answer.assert_not_called(); life.client.load_fresh.assert_not_called()

    def test_unavailable_catalog_and_busy_owners_do_not_offer_an_action(self):
        with TemporaryDirectory() as tmp:
            store=PersonalCatalog(tmp)
            deck=RelayDeck(self.catalog,'watson',POLY_MODEL,catalog_path=Path(tmp)/'00000001.json',personal=store)
            deck.observe(owner(),self.now)
            self.assertIsNone(deck.key('enter',self.now))
        self.deck.observe(owner(busy=True),self.now)
        self.assertIsNone(self.deck.key('enter',self.now))
        self.deck.observe(owner(),self.now)
        self.deck.selection['preferences']['criteria']['input_context']='require'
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

    def test_operator_keys_visible_even_after_a_notice_in_both_decks(self):
        with TemporaryDirectory() as tmp:
            for personal in (None,PersonalCatalog(tmp)):
                for source,preset in ((READY,POLY_MODEL),(CLASSIC,'inkling-classic-150k')):
                    for request in (None,'req-9'):
                        deck=RelayDeck(self.catalog,'watson',preset,personal=personal)
                        state=controlled(source,request)
                        state['request_flow'].update(observed_at=self.now.isoformat(),
                            nodes={'gateway':dict(source='observed',state='active' if request else 'idle')})
                        deck.observe(state,self.now)
                        deck.key('l',self.now)
                        for width,height in ((40,16),(62,20),(80,24),(120,28)):
                            buf=StringIO()
                            Console(file=buf,width=width,height=height,color_system=None).print(deck.render(width,self.now,height))
                            rows=buf.getvalue().splitlines()
                            self.assertLessEqual(len(rows),height)
                            self.assertIn('A abort' if request else 'A abort (idle)',rows[0])
                            self.assertIn('S stop (busy)' if request else 'S stop stack',rows[0])
                            for label in ('←→ profile','↑↓ preset','C context','Enter review','G graphs','L live','Q detach','? keys'):
                                self.assertIn(label,buf.getvalue())
                            self.assertIn('Selected model',buf.getvalue())
                        if request:
                            self.assertEqual(deck.key('a',self.now),'last-resort-abort')
                            self.assertEqual(deck.key('x',self.now),'last-resort-abort')
                            self.assertIsNone(deck.key('s',self.now));self.assertIn('busy',deck.notice.lower())
                        else:
                            self.assertIsNone(deck.key('a',self.now));self.assertIn('abort',deck.notice.lower())
                            self.assertEqual(deck.key('s',self.now),'review-stack-stop')
                        if source==READY:
                            self.assertIsNone(deck.key('f',self.now))

    def test_help_and_context_edit_consume_keys_without_control_dispatch(self):
        life=fake_life(controlled(),READY);answer=Mock()
        self.terminal(iter(['?','s','a','enter','escape','c','q']),answer,life)
        self.assertIn('fixed',self.deck.notice.lower())
        self.assertEqual(self.deck.selection['preset_id'],POLY_MODEL)
        self.deck=RelayDeck(self.catalog,'inkling-v31')
        self.terminal(iter(['c','1','2','s','escape','c',*'131073','\b','2','enter','q']),answer,life)
        self.assertEqual(self.deck.selection['requested_configuration']['context_positions'],131072)
        answer.assert_not_called();life.client.load_fresh.assert_not_called();life.client.inkling_transition.assert_not_called()
        life.client.stop_stack.assert_not_called();life.start_fresh.assert_not_called()

    def test_stack_controls_refuse_conflicts_stale_polls_and_unbound_faked_requests(self):
        for request,key in ((None,'s'),('req-9','a')):
            self.deck.observe(controlled(request=request),self.now)
            self.assertIsNone(self.deck.key(key,self.now+timedelta(seconds=7)))
            for changed in (dict(owned=False),dict(direct=True),dict(generation='d'*48),dict(compact_owner={}),
                            dict(direct_listener_unverified=True),dict(balanced_ready=True)):
                self.deck.observe({**controlled(request=request),**changed},self.now)
                self.assertIsNone(self.deck.key(key,self.now))
        for changed in (dict(id='req-10'),dict(kind='benchmark'),dict(worker_epoch='b'*16),dict(model=CLASSIC_MODEL)):
            state=controlled(request='req-9');state['request_flow']['active'][0].update(changed)
            self.deck.observe(state,self.now)
            self.assertIsNone(self.deck.key('a',self.now))
        state=controlled();state['request_flow']['counters']['ingress']=1
        self.deck.observe(state,self.now);self.assertIsNone(self.deck.key('s',self.now))

    def test_abort_confirmation_pins_exact_request_and_worker_and_does_not_stop_stack(self):
        life=fake_life(controlled(request='req-9'),READY)
        sent=threading.Event()
        def dispatch(lifecycle,target):
            sent.set();return 'verified test receipt'
        with patch('local_stack.civilian_deck.dispatch_last_resort',side_effect=dispatch) as action:
            for reply in ('','STOP','y'):
                answer=Mock(return_value=reply)
                self.terminal(iter(['a','q']),answer,life)
                answer.assert_called_once();action.assert_not_called()
            def changed(prompt):
                life.status.return_value=controlled(request='req-10');return 'ABORT'
            self.terminal(iter(['a','q']),changed,life);action.assert_not_called()
            def keys():
                yield 'a';self.assertTrue(sent.wait(2));yield 'q'
            self.terminal(keys(),lambda _:'ABORT',life)
            action.assert_called_once()
            t=action.call_args.args[1]
            self.assertEqual((t.generation,t.request_id,t.action,t.poly_epoch),(GEN,'req-10','abort','c'*16))
            life.client.stop_stack.assert_not_called();life.start_fresh.assert_not_called()

    def test_stop_confirms_the_live_owner_and_never_queues_or_forces(self):
        from local_stack.civilian_managed_swap import Source
        before=Source('shared',**CLASSIC)
        life=fake_life(controlled(CLASSIC),CLASSIC)  # Unbound highlighted, Classic served.
        sent=threading.Event()
        with patch('local_stack.civilian_managed_swap.listener_process',return_value=None), \
             patch('local_stack.civilian_managed_swap._stop_shared',side_effect=lambda *a:sent.set()) as stop:
            for reply in ('','y','FORCE STOP','ABORT'):
                answer=Mock(return_value=reply)
                self.terminal(iter(['s','q']),answer,life)
                answer.assert_called_once();self.assertIn(CLASSIC_MODEL,answer.call_args.args[0]);stop.assert_not_called()
            changed=threading.Event()
            def replacement():
                changed.set();return {**CLASSIC,'instance':'f'*64}
            def confirm(prompt):
                life.client.managed_swap_source.side_effect=replacement;return 'STOP'
            def replace_keys():
                yield 's';self.assertTrue(changed.wait(2));yield 'q'
            self.terminal(replace_keys(),confirm,life)
            life.client.managed_swap_source.side_effect=None
            stop.assert_not_called()
            def keys():
                yield 's';self.assertTrue(sent.wait(2));yield 'q'
            self.terminal(keys(),lambda _:'STOP',life)
            stop.assert_called_once_with(life,before)
            life.client.stop_stack.assert_not_called();life.start_fresh.assert_not_called()
        state=controlled(EMPTY);state['gateway_status']['admission_state']='aborted'
        self.deck.observe(state,self.now);self.assertEqual(self.deck.key('s',self.now),'review-stack-stop')

    def test_abort_verifies_native_exit_and_does_not_repeat_a_failed_acknowledgement(self):
        from local_stack.civilian_deck import dispatch_last_resort
        from local_stack.request_flow import OwnedBackendMetrics
        from local_stack.registry import StackError
        bridge=dict(pid=21,identity=dict(created='1',executable='python.exe'))
        native=dict(pid=22,identity=dict(created='2',executable='strata-poly.exe'))
        row=dict(**bridge,model=POLY_MODEL,context=POLY_CONTEXT,ready=True,native_worker=native)
        epoch=OwnedBackendMetrics.resident_epoch(row)
        state=controlled(request='req-7');state['gateway_status']['resident_epoch']=epoch
        state['request_flow']['active'][0]['worker_epoch']=epoch
        target=last_resort_target(state,'abort')
        self.assertIsNotNone(target)
        life=fake_life(state,READY)
        life._alive=Mock(return_value=True);life.parent_of=Mock(return_value=20)
        life.abort_inference=Mock(return_value=dict(status='aborted',generation=GEN,request_id='req-7',
                                                    native_closed=True,proxy_cancel_confirmed=False))
        life.clock=Mock(side_effect=[0,10,20])
        with patch('local_stack.civilian_balanced_deck._local_file',return_value=json.dumps(row).encode()), \
             patch('local_stack.civilian_managed_swap.listener_process',return_value=bridge) as port, \
             patch('local_stack.civilian_managed_swap.process_exit_verified') as closed:
            with self.assertRaises(StackError): dispatch_last_resort(life,target)
            life.abort_inference.assert_not_called()
            life.parent_of.return_value=21
            closed.side_effect=[True,False]
            with self.assertRaisesRegex(StackError,'worker exit unverified'): dispatch_last_resort(life,target)
            life.abort_inference.assert_called_once_with(GEN,'req-7')
            self.assertEqual([call.args[0] for call in closed.call_args_list],[bridge,native])
            life.abort_inference.reset_mock();closed.side_effect=[True,True];port.side_effect=[bridge,None]
            self.assertIn('Worker closed',dispatch_last_resort(life,target))
            life.abort_inference.assert_called_once_with(GEN,'req-7')
        life.client.stop_stack.assert_not_called();life.start_fresh.assert_not_called()

    def test_stop_rechecks_traffic_after_confirmation_and_never_retargets_or_forces(self):
        from local_stack.civilian_deck import _stop_stack, _stop_target
        from local_stack.civilian_managed_swap import Source
        life=fake_life(controlled(),READY)
        target=_stop_target(life.status())
        with patch('local_stack.civilian_deck.poll',return_value=(controlled(request='req-9'),self.now,None)), \
             patch('local_stack.civilian_managed_swap._stop_shared') as stop:
            with self.assertRaisesRegex(RuntimeError,'busy'):
                _stop_stack(life,target,Source('shared',**READY))
            stop.assert_not_called();life.client.managed_swap_source.assert_not_called()
        life.client.stop_stack.assert_not_called();life.start_fresh.assert_not_called()

    def test_confirmed_inkling_switch_both_ways_requires_switch_not_load(self):
        for before,after,preset in ((READY,CLASSIC,'inkling-classic-150k'),(CLASSIC,READY,POLY_MODEL)):
            self.deck=RelayDeck(self.catalog,'watson',preset)
            life=fake_life(pair(before),before); done=threading.Event()
            answer=Mock(return_value='LOAD')
            self.terminal(iter(['enter','q']),answer,life)
            self.assertIn('Type SWITCH:',answer.call_args.args[0]); life.client.inkling_transition.assert_not_called()
            def transition(*_):
                life.status.return_value=pair(after); life.client.managed_swap_source.return_value=after
                done.set();return after
            def keys():
                yield 'enter'; self.assertTrue(done.wait(2));yield 'q'
            life.client.inkling_transition.side_effect=transition
            self.terminal(keys(),lambda _:'SWITCH',life)
            life.client.inkling_transition.assert_called_once_with(before,after['model'])
            life.client.load_fresh.assert_not_called();life.client.stop_stack.assert_not_called()

    def test_switch_review_is_pinned_to_source_and_receipt(self):
        busy=pair(READY);busy['busy']=True;busy['gateway_status']['busy']=True
        life=fake_life(busy,READY)
        with self.assertRaisesRegex(RuntimeError,'idle'): _poly_load(life,READY,CLASSIC_MODEL)
        life.client.inkling_transition.assert_not_called()
        life=fake_life(pair(CLASSIC),CLASSIC); reviewed=_poly_source(life)
        life.client.managed_swap_source.return_value=dict(CLASSIC,instance='changed')
        with self.assertRaisesRegex(RuntimeError,'changed'): _poly_load(life,reviewed)
        life.client.inkling_transition.assert_not_called()
        life.client.managed_swap_source.return_value=CLASSIC
        def transition(*_):
            life.status.return_value=pair(READY);life.client.managed_swap_source.return_value=READY
            return dict(READY,instance='other')
        life.client.inkling_transition.side_effect=transition
        with self.assertRaisesRegex(RuntimeError,'not verified'): _poly_load(life,reviewed)
        life.client.inkling_transition.assert_called_once();life.client.load_fresh.assert_not_called()

    def test_stale_worker_uses_reviewed_recovery_only(self):
        state=owner();state['gateway_status']['inkling_transition']=1
        exited=dict(EMPTY,instance='exited:'+'c'*64);life=fake_life(state,exited)
        def transition(*_):
            life.status.return_value=pair(READY); life.client.managed_swap_source.return_value=READY
            return READY
        life.client.inkling_transition.side_effect=transition
        self.assertIn('ready',_poly_load(life,_poly_source(life)))
        life.client.inkling_transition.assert_called_once_with(exited,POLY_MODEL)
        life.client.load_fresh.assert_not_called();life.client.stop_stack.assert_not_called()

    def test_traffic_stays_visible_between_polls_without_misattributing_old_workers(self):
        from local_stack.request_flow import RequestFlow
        for source in (READY,CLASSIC):
            state=pair(source);gw=state['gateway_status'];epoch='a'*16;gw['resident_epoch']=epoch
            clock=[0]; flow=RequestFlow(GEN,clock=lambda:clock[0],utc=lambda:self.now.isoformat())
            r=flow.begin('inference');flow.describe(r,source['model'],True);flow.accept(r);flow.bind_worker(r,epoch)
            def display(width=120,age=0):
                self.deck.observe(state,self.now)
                stream=StringIO();Console(file=stream,width=width,color_system=None).print(self.deck._path(self.now+timedelta(seconds=age),width,compact=width<100))
                return stream.getvalue()
            flow.stage(r,'streaming');gw['request_flow']=flow.snapshot()
            self.assertIn('Active · gateway inference · streaming',display())
            self.assertIn('Active · inference',display(40))
            clock[0]=.05;flow.finish(r,'completed');gw['request_flow']=flow.snapshot()
            for width in (40,55,80,120):
                self.assertIn('request completed 1s ago',display(width,1))
                self.assertNotIn('Active',display(width,1))
            self.assertNotIn('ago',display(age=5))
            for change in (dict(model='different'),dict(kind='benchmark'),dict(admitted=False),
                           dict(ended_at=(self.now+timedelta(seconds=3)).isoformat()),dict(worker_epoch='other')):
                gw['request_flow']=flow.snapshot();gw['request_flow']['recent'][0].update(change)
                self.assertNotIn('ago',display())
            gw['request_flow']=flow.snapshot();gw['resident_epoch']='restarted'
            gw['request_flow']['backend']=dict(stale=False,epoch=epoch,generated_tokens_total=77,source='authenticated_metrics',observed_at=self.now.isoformat())
            self.assertNotIn('ago',display());self.assertNotIn('77 tokens',display())
            gw['request_flow']['generation']='wrong';self.assertNotIn('posts',display())

    def test_no_native_claim_while_loading_but_gateway_activity_survives(self):
        state=owner(busy=True);gw=state['gateway_status']
        gw['request_flow']=dict(generation=GEN,route='headroom_litellm',observed_at=self.now.isoformat(),
            nodes={'gateway':dict(source='observed',state='active')},active=[dict(kind='benchmark',stage='benchmark')])
        self.deck.observe(state,self.now)
        stream=StringIO();Console(file=stream,width=120,color_system=None).print(self.deck._path(self.now,120))
        text=stream.getvalue(); self.assertIn('Active · gateway benchmark',text)
        self.assertNotIn('[Headroom]',text);self.assertNotIn('[PolyStrata]',text)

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

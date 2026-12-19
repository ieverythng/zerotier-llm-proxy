import unittest
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from types import SimpleNamespace
from local_stack import civilian_managed_swap as s, managed_swap_control as g
from local_stack.registry import StackError
from local_stack import poly_profile as poly

CLASSIC = s.Source('shared','stable','inkling2-mini-long',150016,'worker',False)
DAILY = s.Source('compact','new','qwen4-compact-stock',195584)


class ManagedSwapTests(unittest.TestCase):
    def exited_poly_server(self):
        row=dict(model=poly.MODEL,context=poly.CTX,ready=True,pid=555,identity={'created':'1'},
                 profile=poly.profile(), native_worker=dict(pid=556,identity={'created':'2'}))
        child=Mock(pid=555); child.poll.return_value=1
        runtime=SimpleNamespace(state_lock=threading.RLock(),record=row,child=child,
                                supervisor_generation='stable',backend_port=18081,identify=Mock(return_value=None),
                                acquire=Mock(),release=Mock(),_start=Mock(),_check_health=Mock(),_backend_idle=Mock(),
                                _listener_present=Mock(return_value=False),_stop_current=Mock(),_read_state=Mock(return_value=row))
        runtime.load=Mock(side_effect=lambda m,n,before_load:before_load())
        return SimpleNamespace(runtime=runtime,_stop_owner=lambda:({'generation':'stable'},None,None),direct=False)

    @patch('local_stack.runtime.listener_pids',return_value=[])
    @patch('local_stack.runtime.process_exit_verified',return_value=True)
    def test_exited_poly_requires_separate_review_and_recheck_under_admission(self,exited,listener):
        server=self.exited_poly_server(); r=server.runtime
        source=g.current_source(server)
        self.assertTrue(source['instance'].startswith('exited:')); self.assertIsNone(source['model'])
        r._stop_current.assert_not_called()
        body=dict(expected_generation='stable',model=poly.MODEL,context=poly.CTX)
        with self.assertRaises(StackError): g.load_fresh(server,body)
        for unavailable in ([777],None):
            listener.return_value=unavailable
            with self.assertRaises(StackError): g.current_source(server)
        listener.return_value=[]
        with TemporaryDirectory() as tmp, patch.object(g,'_exclusive'), patch.object(g,'_profiles',return_value={poly.MODEL:poly.profile()}), patch.object(g,'_preflight') as check:
            r.state_dir=Path(tmp); marker=r.state_dir/'owned-model.json'; marker.touch()
            child=r.child; request=dict(source=source,model=poly.MODEL)
            check.side_effect=lambda *_:setattr(listener,'return_value',[777])
            with self.assertRaises(StackError): g.inkling_transition(server,request)
            self.assertTrue(marker.exists()); r._start.assert_not_called(); self.assertIsNotNone(r.record)
            listener.return_value=[];check.side_effect=None
            def start(*args,**kwargs):
                self.assertIsNone(r.record); self.assertIsNone(r.child); self.assertFalse(marker.exists())
                raise StackError('cold refusal',503)
            r._start.side_effect=start
            with self.assertRaisesRegex(StackError,'cold refusal'): g.inkling_transition(server,request)
            r._start.assert_called_once(); r._stop_current.assert_not_called(); child.terminate.assert_not_called()
            self.assertTrue(all(call.kwargs=={'allow_reuse':False} for call in exited.call_args_list))
            self.assertEqual(r.acquire.call_count,2); self.assertEqual(r.release.call_count,2)

    @patch('local_stack.runtime.listener_pids',return_value=[])
    @patch('local_stack.runtime.process_exit_verified',return_value=True)
    def test_missing_listener_alone_never_proves_an_empty_slot(self,exited,listener):
        for change in (lambda r:setattr(r.child.poll,'return_value',None),
                       lambda r:setattr(r,'child',None),lambda r:setattr(r.child,'pid',556),
                       lambda r:r.record.update(ready=False),lambda r:r.record.update(model=CLASSIC.model),
                       lambda r:r.record.update(context=1234),lambda r:setattr(r,'supervisor_generation','other'),
                       lambda r:r.record.pop('native_worker'),lambda r:r.record.update(profile={}),
                       lambda r:setattr(r.identify,'return_value',{'created':'new'}),
                       lambda r:setattr(r._listener_present,'return_value',True),
                       lambda r:setattr(exited,'return_value',False)):
            server=self.exited_poly_server(); r=server.runtime; change(r)
            with self.assertRaises(StackError): g.current_source(server)
            r._stop_current.assert_not_called()

    def test_switch_admits_only_the_reviewed_pair_and_never_blindly_releases(self):
        server=self.exited_poly_server(); r=server.runtime
        source=CLASSIC.gateway_body(); body=dict(source=source,model=poly.MODEL)
        for bad in (dict(body,model=CLASSIC.model),dict(body,model='other'),dict(body,context=poly.CTX),
                    dict(body,source=dict(source,direct=0)),dict(body,source=dict(source,context=150016.0)),
                    dict(body,source=dict(source,context=200192))):
            with self.assertRaises(StackError): g.inkling_transition(server,bad)
        r.acquire.assert_not_called()
        r.record.update(model=CLASSIC.model,profile={'id':CLASSIC.model});r.record.pop('native_worker')
        r.child.poll.return_value=None
        profiles={CLASSIC.model:r.record['profile'],poly.MODEL:poly.profile()}
        dest=dict(source,model=poly.MODEL,instance='after')
        with patch.object(g,'_exclusive'),patch.object(g,'_profiles',return_value=profiles), patch.object(g,'_preflight') as check, \
             patch.object(g,'current_source') as read,patch.object(g,'_vacant',return_value=True),patch.object(g,'_gone',return_value=True):
            read.side_effect=[source,dict(source,instance='other')]
            with self.assertRaises(StackError): g.inkling_transition(server,body)
            read.side_effect=[source];check.side_effect=StackError('no reserve')
            with self.assertRaisesRegex(StackError,'no reserve'): g.inkling_transition(server,body)
            r._stop_current.assert_not_called();r._start.assert_not_called()
            check.side_effect=None;read.side_effect=[source,source]
            with self.assertRaisesRegex(StackError,'closure'): g.inkling_transition(server,body)
            r._start.assert_not_called()
            r._stop_current.side_effect=lambda:setattr(r.child.poll,'return_value',0)
            read.side_effect=[source,source,dest]
            self.assertEqual(g.inkling_transition(server,body),dest)
            r._start.assert_called_once_with(poly.profile(),poly.CTX,require_listener=True)
            self.assertEqual(r.release.call_count,4)

    @patch('local_stack.runtime.private_resident_mib',return_value=1579)
    @patch('local_stack.poly_memory.WddmProcessMemory')
    def test_release_projection_counts_only_the_exact_workers_private_ram(self,meter,private):
        r=self.exited_poly_server().runtime
        r.record.update(model=CLASSIC.model);r.record.pop('native_worker');r.base_registry={'resources':{}}
        sample=meter.return_value.__enter__.return_value.sample
        sample.return_value=dict(identity_verified=True,status='available',dedicated_mib=13508)
        snapshot=dict(available_ram_gib=3552/1024,free_vram_mib=1401)
        g._project_release(r,poly.profile(),snapshot)
        private.assert_called_once_with(r.record)
        private.return_value=0
        with self.assertRaisesRegex(StackError,'Current model preserved'): g._project_release(r,poly.profile(),snapshot)
        private.return_value=1579;sample.return_value['dedicated_mib']=13000
        with self.assertRaises(StackError): g._project_release(r,poly.profile(),snapshot)
        sample.return_value['identity_verified']=False
        with self.assertRaisesRegex(StackError,'Cannot estimate'): g._project_release(r,poly.profile(),snapshot)
        r._start.assert_not_called();r._stop_current.assert_not_called()

    def test_confirmed_shared_to_compact_stops_then_checks_empty_then_starts_once(self):
        plan = s.SwapPlan(CLASSIC,s.Target(DAILY.owner,DAILY.model,DAILY.context)); life=Mock()
        sequence=[]
        with patch.object(s,'_observe', side_effect=lambda _: sequence.append('observe') or {1:CLASSIC,3:None,5:DAILY}[len(sequence)]), \
             patch.object(s,'_stop_shared',side_effect=lambda *a:sequence.append('stop')), \
             patch.object(s.compact,'check_cold_admission'), \
             patch.object(s.compact,'control',side_effect=lambda *a:sequence.append('start') or {'generation':'new'}):
            self.assertIn('Qwen4 Daily', s.execute(life,plan))
        self.assertEqual(sequence,['observe','stop','observe','start','observe'])
        life.force_stop.assert_not_called()

    @patch('local_stack.runtime.listener_pids',return_value=[])
    def test_transition_rejects_unfinished_posts_even_without_an_active_inference(self,ports):
        server=self.exited_poly_server();r=server.runtime
        r.registry_path=poly.ROOT/'config/models.json';r.state_dir=poly.ROOT/'.runtime/local-stack'
        r.admission_state='open';r.wide_guard=None;r.wide_fault=False
        server.server_address=('127.0.0.1',4141);server.upstream='http://127.0.0.1:18083/v1'
        from local_stack.request_flow import RequestFlow
        server.request_flow=RequestFlow('stable')
        g._exclusive(server,'stable')
        event=server.request_flow.begin('inference')
        with self.assertRaisesRegex(StackError,'pending'): g._exclusive(server,'stable')
        server.request_flow.accept(event)
        with self.assertRaisesRegex(StackError,'pending'): g._exclusive(server,'stable')
        server.request_flow.finish(event,'completed')
        g._exclusive(server,'stable')
        with self.assertRaises(StackError): g._exclusive(server,'different')
        for result in ([567],None):
            ports.return_value=result
            with self.assertRaises(StackError): g._exclusive(server,'stable')
        r._start.assert_not_called();r._stop_current.assert_not_called()

    def test_replacement_source_or_non_exclusive_post_stop_refuses_no_force(self):
        plan=s.SwapPlan(CLASSIC,s.Target('compact',DAILY.model,DAILY.context)); life=Mock()
        changed=s.Source('shared','stable',CLASSIC.model,CLASSIC.context,'different',False)
        for observations, calls in (([changed],0),([CLASSIC,changed],1)):
            with patch.object(s,'_observe',side_effect=observations),patch.object(s,'_stop_shared') as stop,patch.object(s.compact,'control') as start:
                with self.assertRaises(StackError): s.execute(life,plan)
                self.assertEqual(stop.call_count,calls); start.assert_not_called()
        life.force_stop.assert_not_called()

    def test_cold_refusal_explains_headroom_and_never_launches(self):
        row=dict(advisory=True,context=195584,model_started=False,passed=False,
                 available_ram_mib=7263.4,minimum_ram_mib=7547.6,free_vram_mib=15152,minimum_vram_mib=14962)
        plan=s.SwapPlan(CLASSIC,s.Target('compact',DAILY.model,DAILY.context)); life=Mock()
        import json
        with patch.object(s,'_observe',side_effect=[CLASSIC,None]),patch.object(s,'_stop_shared'), \
             patch.object(s.compact,'_command',return_value=SimpleNamespace(stdout=json.dumps(row),returncode=2)),patch.object(s.compact,'control') as start:
            with self.assertRaisesRegex(StackError,r'RAM 7,263.4/7,547.6 MiB'):
                s.execute(life,plan)
            start.assert_not_called()

    def test_compact_to_shared_binds_fresh_start_and_actual_destination(self):
        target=s.Target('shared',CLASSIC.model,150016); life=Mock()
        life.start_fresh.return_value={'generation':'stable'}
        with patch.object(s,'_observe',side_effect=[DAILY,None,CLASSIC]), patch.object(s,'_stop_compact') as stop:
            self.assertIn('Inkling Classic',s.execute(life,s.SwapPlan(DAILY,target)))
            stop.assert_called_once_with(life,DAILY)
        life.start_fresh.assert_called_once_with(CLASSIC.model,150016,direct=False)
        life.start.assert_not_called()

    def test_compact_drain_uses_exact_owner_and_waits_for_verified_exit(self):
        life=Mock(); life.clock.side_effect=[0,1,2]; life.port_probe.return_value=False
        rows=[{'generation':'new','state':'draining','owned':True},{'generation':'new','state':'stopped','owned':False}]
        with patch.object(s,'compact_status',side_effect=rows),patch.object(s,'process_exit_verified',return_value=True) as proved,patch.object(s,'listener_process',return_value=None),patch.object(s.compact,'control') as stop:
            s._stop_compact(life,DAILY)
            stop.assert_called_once_with(life,'stop',generation='new'); proved.assert_called_once_with(rows[1])

    def test_stale_resident_compare_happens_inside_gateway_admission(self):
        runtime=SimpleNamespace(state_lock=__import__('threading').RLock(),record=None,child=None,_listener_present=lambda:False)
        server=SimpleNamespace(runtime=runtime,_stop_owner=lambda:({'generation':'stable'},None,None),direct=False)
        server.stop_stack=Mock(side_effect=lambda _,before_stop,defer_invalidation:before_stop())
        with self.assertRaisesRegex(StackError,'resident changed'): g.stop_source(server,CLASSIC.gateway_body())
        self.assertIs(server.stop_stack.call_args.kwargs['defer_invalidation'],True)
        def load(m,n,before_load): return before_load()
        runtime.load=Mock(side_effect=load)
        with self.assertRaisesRegex(StackError,'destination changed'):
            g.load_fresh(server,{'expected_generation':'different','model':'inkling2-mini-long','context':150016})

"""Exercise the guarded stop over real ephemeral loopback HTTP; no model or supervisor is stopped."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from local_stack.client import StackClient
from local_stack.gateway import GatewayServer
from local_stack.registry import StackError
from local_stack.runtime import ModelRuntime
from tests.test_local_stack_core import fixture_model


class HandoffHTTP(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);root=Path(temp.name)
        registry=root/'models.json';registry.write_text(json.dumps({'schema_version':1,'models':[fixture_model(root)]}))
        self.identity={'executable':'fixture','created':'123'}
        self.runtime=r=ModelRuntime(registry,root/'state',resources=lambda:{},identify=lambda pid:self.identity,terminate=Mock())
        r.supervisor_generation='g1';r.record={'pid':120,'identity':self.identity.copy(),'model':'saluki27b','context':8192,'ready':True,'profile':r.find_model('saluki27b')}
        r.child=Mock(pid=120,poll=Mock(return_value=None))
        self.listener=Mock(side_effect=lambda _: {'pid':self.listener_pid,'identity':self.identity.copy()})
        self.listener_pid=120
        self.enterContext(patch('local_stack.gateway.listener_process',self.listener))
        r._backend_idle=Mock();r._listener_present=lambda:False
        self.server=s=GatewayServer(('127.0.0.1',0),r,inference_key='i'*48,control_key='c'*48)
        self.owner={'generation':'g1','handoff_return_protocol':1,'pid':1,'identity':{'created':'one'},'direct':False,'registry_path':str(registry)}
        self.gateway={'pid':2,'identity':{'created':'two'}}
        s._stop_owner=lambda:(self.owner,self.gateway,'k'*48)
        thread=threading.Thread(target=s.serve_forever,daemon=True);thread.start()
        self.addCleanup(s.server_close);self.addCleanup(s.shutdown)
        self.client=StackClient('http://127.0.0.1:'+str(s.server_port),state_dir=r.state_dir)
        (r.state_dir/'control.token').write_text('c'*48)

    def test_idle_unchanged_source_can_be_stopped_once(self):
        source=self.client.handoff_source()
        self.assertEqual(source['model'],'saluki27b');self.assertEqual(source['context'],8192)
        self.assertNotIn('fixture',json.dumps(source));self.runtime.terminate.assert_not_called()
        ack=self.client.stop_handoff_source(source)
        self.assertEqual(ack['generation'],'g1');self.assertEqual(ack['status'],'stopping')
        self.runtime.terminate.assert_called_once();self.assertEqual(self.runtime.admission_state,'stopping')
        self.assertTrue((self.runtime.state_dir/'stop-intent.json').is_file())
        self.assertEqual(ack['released_instance'],source['instance'])
        with self.assertRaises(StackError): self.client.stop_handoff_source(source)
        self.runtime.terminate.assert_called_once()

    def destination(self,ticket):
        r=self.runtime
        self.listener_pid=121
        child=Mock(pid=121);child.poll.return_value=None
        dest=ModelRuntime(r.registry_path,r.state_dir,resources=lambda:{'available_ram_gib':10,'free_vram_mib':15000,'gpu_utilization_percent':0},
                          spawn=Mock(return_value=child),identify=lambda pid:self.identity,terminate=Mock())
        dest.supervisor_generation='g2'; dest._check_health=Mock();dest._backend_idle=Mock();dest._listener_present=lambda:False
        server=GatewayServer(('127.0.0.1',0),dest,inference_key='i'*48,control_key='c'*48)
        owner={**self.owner,'generation':'g2','return_id':ticket['return_id'],'released_generation':'g1'}
        server._stop_owner=lambda:(owner,self.gateway,'new-key')
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        new_client=StackClient('http://127.0.0.1:'+str(server.server_port),state_dir=r.state_dir)
        return dest,new_client

    def test_return_to_empty_new_generation_without_persisting_context(self):
        from unittest.mock import patch
        import os
        source=self.client.handoff_source();ack=self.client.stop_handoff_source(source)
        ticket=ack['return_ticket'];self.assertNotIn('fixture',json.dumps(ticket))
        dest,new_client=self.destination(ticket)
        with patch.dict(os.environ,LLAMA_CPP_API_KEY='fixture-auth'):
            restored=new_client.restore_handoff(ticket,'g2')
        dest.spawn.assert_called_once()
        self.assertEqual(restored['status'],'restored');self.assertEqual(restored['context'],8192)
        self.assertNotEqual(restored['instance'],source['instance']);self.assertEqual(restored['model'],source['model'])
        self.assertFalse((self.runtime.state_dir/'overrides.json').exists())
        dest.record=None
        with self.assertRaisesRegex(StackError,'already been attempted'):new_client.restore_handoff(ticket,'g2')
        dest.spawn.assert_called_once()

    def test_switch_coordinator_uses_authenticated_release_and_return(self):
        import os,time
        from unittest.mock import patch
        from types import SimpleNamespace
        from local_stack.civilian_switch import switch_session
        from local_stack.civilian_profiles import CATALOG,read_catalog,preview
        target=preview(read_catalog(CATALOG),'qwen4','qwen4-daily');events=[]
        def release(source):
            ack=self.client.stop_handoff_source(source)
            self.assertEqual(ack['released_instance'],source['instance']);self.server.shutdown();self.server.server_close()
            events.append('source closed')
            return dict(status='stopped',state='stopped',running=False,return_ticket=ack['return_ticket'])
        def native():
            events.append('console closed')  # Test double: no native child.
        def restore(ticket):
            dest,client=self.destination(ticket)
            with patch.dict(os.environ,LLAMA_CPP_API_KEY='fixture-auth'):ack=client.restore_handoff(ticket,'g2')
            self.assertEqual(client.handoff_source()['instance'],ack['instance']);events.append('return verified');return ack
        life=SimpleNamespace(handoff_source=self.client.handoff_source,stop_handoff_source=release,restore_handoff=restore)
        status=switch_session(target,lifecycle=life,resolve=lambda:target,check_files=lambda:None,
                              sample=lambda:dict(at=time.time(),ram_mib=4200,vram_mib=15000),confirm=lambda _:True,
                              run_native=native,tell=lambda _:None)
        self.assertEqual((status,events),('restored',['source closed','console closed','return verified']))

    def test_return_never_adopts_another_supervisor_or_replaces_a_resident(self):
        source=self.client.handoff_source();ticket=self.client.stop_handoff_source(source)['return_ticket']
        self.owner.update(generation='g2',released_generation='g1',return_id=ticket['return_id']);self.runtime.supervisor_generation='g2'
        self.runtime.admission_state='open';self.runtime._start=Mock();self.runtime.terminate.reset_mock()
        for change in ({'model':'another'}, {'return_id':'0'*32}, {'context':4096}, {'route':'direct'}):
            with self.assertRaises(StackError):self.client.restore_handoff({**ticket,**change},'g2')
        with self.assertRaises(StackError):self.client.restore_handoff(ticket,'g1')
        self.owner['return_id']='someone-else'
        with self.assertRaisesRegex(StackError,'expected new'):self.client.restore_handoff(ticket,'g2')
        self.owner['return_id']=ticket['return_id'];self.runtime.record={'model':'other resident'}
        with self.assertRaisesRegex(StackError,'empty backend'):self.client.restore_handoff(ticket,'g2')
        self.runtime.record=None;self.runtime._listener_present=lambda:True
        with self.assertRaisesRegex(StackError,'empty backend'):self.client.restore_handoff(ticket,'g2')
        self.runtime._listener_present=lambda:False
        Path(self.runtime.find_model(ticket['model'])['path']).write_bytes(b'changed GGUF fixture')
        with self.assertRaisesRegex(StackError,'artifact changed'):self.client.restore_handoff(ticket,'g2')
        self.runtime._start.assert_not_called();self.runtime.terminate.assert_not_called()
        self.assertFalse((self.runtime.state_dir/'handoff-returns').exists())

    def test_return_memory_gate_refuses_stale_missing_nan_and_low_measurements(self):
        from unittest.mock import patch
        from local_stack.runtime import ReturnPressureError
        model=self.runtime.find_model('saluki27b')
        for ram,vram,lag in [(0.8,4000,0),(8,895,0),(8,None,0),(float('nan'),4000,0),(8,4000,3)]:
            self.runtime.resources=lambda:{'available_ram_gib':ram,'free_vram_mib':vram}
            with self.subTest(ram=ram,vram=vram,lag=lag),patch('time.time',side_effect=[1000,1000+lag]),self.assertRaises(ReturnPressureError):
                self.runtime._telemetry_gate(model,return_guard=True)

    def assert_refused(self,source,status=409):
        with self.assertRaises(StackError) as exc: self.client.stop_handoff_source(source)
        self.assertEqual(exc.exception.status,status);self.runtime.terminate.assert_not_called()
        self.assertFalse((self.runtime.state_dir/'stop-intent.json').exists())
        self.assertEqual(self.runtime.admission_state,'open')

    def test_same_alias_and_context_replaced_at_admission_boundary(self):
        source=self.client.handoff_source(); orig=self.runtime.acquire
        def acquire(op):
            orig(op);self.identity['created']='new';self.runtime.record['identity']=self.identity.copy()
        self.runtime.acquire=acquire
        self.assert_refused(source);self.runtime._backend_idle.assert_not_called()

    def test_inference_slot_and_backend_idle_refuse_without_unload(self):
        source=self.client.handoff_source();self.runtime.acquire('inference')
        try: self.assert_refused(source)
        finally: self.runtime.release()
        self.runtime._backend_idle.side_effect=StackError('Fixture backend is busy.',409)
        self.assert_refused(source)

    def test_expired_modified_or_foreign_receipt_never_downgrades(self):
        self.server.handoff.clock=lambda:42_000_000_000
        source=self.client.handoff_source()
        for change in ({'seal':'f'*64},{'context':4096},{'generation':'g2'},{'route':'direct'},{'model':'other'}, {'extra':True},{'issued_ns':42_000_000_001}):
            with self.subTest(change=change): self.assert_refused({**source,**change})
        self.server.handoff.clock=lambda:62_000_000_001
        self.assert_refused(source)

    def test_inference_credential_cannot_observe_or_release_source(self):
        source=self.client.handoff_source(); (self.runtime.state_dir/'control.token').write_text('i'*48)
        with self.assertRaises(StackError) as error:self.client.handoff_source()
        self.assertEqual(error.exception.status,401);self.assert_refused(source,401)

    def test_listener_replacement_invalidates_sealed_source_without_unload(self):
        source=self.client.handoff_source()
        self.listener_pid=999
        self.assert_refused(source)

    def test_changed_profile_supervisor_or_live_identity_invalidates_observation(self):
        source=self.client.handoff_source();self.runtime.record['profile']['batch_size']+=1
        self.assert_refused(source);self.runtime.record['profile']['batch_size']-=1
        self.owner['identity']['created']='later';self.assert_refused(source)
        self.identity['created']='recycled';self.assert_refused(source)

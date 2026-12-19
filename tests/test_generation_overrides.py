from contextlib import contextmanager, nullcontext
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from local_stack.lifecycle import StackLifecycle
from local_stack.runtime import ModelRuntime, StackError

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    compact=importlib.import_module('compact_serve')


class WindowsExitProofTests(unittest.TestCase):
    def test_signaled_windows_process_without_queryable_image_is_still_exited(self):
        from local_stack import runtime
        kernel=Mock()
        kernel.OpenProcess.return_value=12
        kernel.WaitForSingleObject.return_value=0
        with patch.object(runtime.os,'name','nt'), patch.object(runtime.ctypes,'WinDLL',return_value=kernel,create=True), patch.object(runtime,'_windows_identity',return_value=None):
            self.assertTrue(runtime.process_exit_verified({'pid':800,'identity':{'created':'captured'}}))
        kernel.CloseHandle.assert_called_once()

    def test_live_or_unqueryable_windows_process_still_requires_identity(self):
        from local_stack import runtime
        kernel=Mock()
        kernel.OpenProcess.return_value=12
        kernel.WaitForSingleObject.return_value=258
        with patch.object(runtime.os,'name','nt'), patch.object(runtime.ctypes,'WinDLL',return_value=kernel,create=True), patch.object(runtime,'_windows_identity',return_value=None):
            self.assertFalse(runtime.process_exit_verified({'pid':800,'identity':{'created':'captured'}}))


class GenerationOverrideTests(unittest.TestCase):
    def runtime(self, folder):
        child=Mock(pid=77); child.poll.side_effect=[None,0]
        record=dict(pid=77,identity={'created':'original'},ready=True)
        r=ModelRuntime.__new__(ModelRuntime)
        r.state_lock=threading.RLock(); r.state_dir=Path(folder); r.backend_port=18081
        r.supervisor_generation='g-current'; r.admission_state='open'; r.operation='inference'
        r.record=record; r.child=child; r.wide_guard=None; r.override_request=('req-2',record,child)
        r.identify=Mock(return_value=record['identity']); r._listener_present=Mock(return_value=False)
        return r,child,{'pid':77,'identity':record['identity']}

    def test_abort_rejects_stale_request_generation_and_foreign_listener(self):
        with tempfile.TemporaryDirectory() as folder, patch('local_stack.runtime.listener_process',return_value={'pid':78}):
            r,child,_=self.runtime(folder)
            for generation,request in (('g-old','req-2'),('g-current','req-1'),('g-current','req-2')):
                with self.assertRaises(StackError): r.force_override(generation,Mock(),request_id=request)
            child.terminate.assert_not_called(); self.assertEqual(r.admission_state,'open')

    def test_abort_only_original_child_no_proxy_cancel_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            r,child,listener=self.runtime(folder)
            with patch('local_stack.runtime.listener_process',side_effect=[listener,None]):
                result=r.force_override('g-current',Mock(),request_id='req-2')
            child.terminate.assert_called_once_with(); child.wait.assert_called_once_with(timeout=10)
            self.assertTrue(result['native_closed']); self.assertFalse(result['proxy_cancel_confirmed'])
            self.assertEqual(r.admission_state,'aborted'); self.assertIsNone(r.record)

    def test_force_submits_intent_only_after_native_and_listener_close(self):
        with tempfile.TemporaryDirectory() as folder:
            r,child,listener=self.runtime(folder); submit=Mock(return_value={'status':'stopping'})
            with patch('local_stack.runtime.listener_process',side_effect=[listener,None]):
                self.assertEqual(r.force_override('g-current',Mock(),submit_stop=submit),{'status':'stopping'})
            submit.assert_called_once_with(); self.assertEqual(r.admission_state,'stopping')

    def test_failed_wait_preserves_seal_and_does_not_submit_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            r,child,listener=self.runtime(folder); submit=Mock()
            child.wait.side_effect=subprocess.TimeoutExpired('fixture',10)
            with patch('local_stack.runtime.listener_process',return_value=listener), self.assertRaises(StackError):
                r.force_override('g-current',Mock(),submit_stop=submit)
            submit.assert_not_called(); self.assertEqual(r.admission_state,'stopping'); self.assertIs(r.child,child)

    def test_lifecycle_rejects_replaced_generation_and_observes_closure(self):
        life=StackLifecycle.__new__(StackLifecycle)
        life.action_lock=threading.Lock(); life.client=Mock(); life.clock=lambda:0; life.stop_timeout=1
        life._occupied=Mock(return_value=[]); life._alive=Mock(return_value=True)
        life._record=Mock(return_value={'generation':'g-current','pid':70,'identity':{'created':'owner'},'children':[]})
        life.status=Mock(return_value={'state':'running','owned':True,'busy':True,'generation':'g-current'})
        life.client.force_stop_stack.return_value={'status':'stopping','generation':'g-current'}
        with self.assertRaises(StackError): life.force_stop('g-old')
        life.client.force_stop_stack.assert_not_called()
        with patch('local_stack.lifecycle.process_exit_verified',return_value=True):
            self.assertEqual(life.force_stop('g-current')['state'],'stopped')
        life.client.force_stop_stack.assert_called_once_with('g-current')
        life.client.stop_stack.assert_not_called()

    def test_compact_rechecks_active_request_and_child_under_override_gate(self):
        child=Mock(pid=88); child.poll.side_effect=[None,1]
        worker=SimpleNamespace(process=child); session=SimpleNamespace(worker=worker)
        record=dict(generation='g',pid=99,identity={'created':'owner'},instance='instance')
        intent=dict(action='abort-inference',generation='g',request_id='chatcmpl-old',nonce='n',owner_pid=99,owner_identity=record['identity'],instance='instance')
        with patch.object(compact,'process_identity',side_effect=lambda pid: record['identity'] if pid==99 else {'created':'worker'}), patch.object(compact,'listener_process',return_value={'pid':99,'identity':record['identity']}):
            ctl=compact.Override(session,record,threading.Event()); ctl.active='chatcmpl-current'
            self.assertFalse(ctl.apply(intent)); child.terminate.assert_not_called()
            self.assertTrue(ctl.apply(intent|{'request_id':'chatcmpl-current'}))
        self.assertTrue(ctl.draining.is_set()); child.terminate.assert_called_once_with()
        self.assertTrue(ctl.result['native_closed']); self.assertFalse(ctl.result['stack_closed'])

    def test_idle_compact_force_finalizes_exact_nonce_on_clean_or_exceptional_exit(self):
        generation='00000000-0000-0000-0000-000000000001'
        nonce='00000000-0000-0000-0000-000000000002'
        for mode in ('clean','exception','timeout','replaced'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                root=Path(folder); token=root/'inference.token'; token.write_text('fixture',encoding='ascii')
                visible=False; exited=False; identities={'owner':{'created':'owner'},'child':{'created':'child'}}
                child=Mock(pid=77); child.poll.side_effect=lambda: 1 if exited else None
                def wait(**_):
                    nonlocal exited
                    if mode=='timeout': raise subprocess.TimeoutExpired('fixture',10)
                    exited=True
                child.wait.side_effect=wait
                session=SimpleNamespace(worker=SimpleNamespace(process=child,instance_id='instance'),deadline=compact.time.monotonic()+60,
                                        faulted=False,lock=threading.Lock(),check=Mock())
                @contextmanager
                def daily(*args,**kwargs):
                    yield session
                    if mode=='exception': raise RuntimeError('mock native nonzero exit')
                @contextmanager
                def frontend(*args, recheck_client):
                    nonlocal visible
                    self.assertIs(recheck_client, True)
                    visible=True
                    (root/('override-'+generation+'.json')).write_text(json.dumps(dict(action='force-stop',
                        generation=generation,request_id=None,nonce=nonce,owner_pid=99,owner_identity=identities['owner'],
                        instance='instance')),encoding='utf-8')
                    try: yield Mock(worker_failed=False)
                    finally: visible=False
                child_reads=0
                def identify(pid):
                    nonlocal child_reads
                    if pid==99: return identities['owner']
                    child_reads+=1
                    if mode=='replaced' and child_reads>1: return {'created':'replacement'}
                    return identities['child']
                with patch.multiple(compact,STATE=root,TOKEN=token,_secure=Mock(),os=Mock(getpid=Mock(return_value=99)),
                        SupervisorLock=lambda _:nullcontext(),daily_session=daily,create_frontend=frontend,
                        process_identity=identify,port_open=lambda _:False,
                        listener_process=lambda _:({'pid':99,'identity':identities['owner']} if visible else None)), \
                        patch.object(compact.threading,'Thread'), patch.object(compact.time,'sleep') as sleep:
                    if mode=='replaced':
                        sleep.side_effect=lambda _: (root/('stop-'+generation)).touch()
                    if mode=='timeout':
                        with self.assertRaises(RuntimeError): compact.serve(generation)
                    else: compact.serve(generation)
                state=json.loads((root/'state.json').read_text(encoding='utf-8'))
                receipt=json.loads((root/'override-result.json').read_text(encoding='utf-8'))
                self.assertEqual((receipt['generation'],receipt['nonce']),(generation,nonce))
                self.assertFalse(receipt['stack_closed'])
                if mode in ('clean','exception'):
                    child.terminate.assert_called_once_with()
                    self.assertEqual(state['state'],'stopped'); self.assertEqual(state['override_result'],receipt)
                    self.assertTrue(receipt['native_closed']); self.assertTrue(receipt['frontend_closed'])
                    with patch.multiple(compact,STATE=root,process_identity=lambda _:None,
                            listener_process=lambda _:None,port_open=lambda _:False), patch.object(sys,'argv',['compact','status']), \
                            patch('builtins.print') as output, patch.object(compact,'process_exit_verified',side_effect=[False,True]):
                        compact.main(); compact.main()
                        results=[json.loads(c.args[0])['override_result'] for c in output.call_args_list]
                    self.assertEqual([(r['nonce'],r['stack_closed']) for r in results],[(nonce,False),(nonce,True)])
                elif mode=='timeout':
                    child.terminate.assert_called_once_with()
                    self.assertEqual((state['state'],receipt['status']),('failed','uncertain'))
                    self.assertFalse(receipt['native_closed'])
                else:
                    child.terminate.assert_not_called(); self.assertEqual(receipt['status'],'refused')

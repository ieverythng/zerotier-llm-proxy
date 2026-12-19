"""Gateway queue integration with in-memory HTTP handlers and a stub upstream."""
from email.message import Message
from io import BytesIO
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from local_stack.gateway import GatewayHandler
from local_stack.inkling_wait import InklingWait
from local_stack.request_flow import RequestFlow
from local_stack.registry import StackError
from local_stack.runtime import ModelRuntime

MODEL='inkling2-mini-long'


class GatewayQueueTests(unittest.TestCase):
    def setUp(self):
        r=self.runtime=ModelRuntime.__new__(ModelRuntime)
        r.state_lock=threading.RLock(); r.lock=threading.Lock(); r.operation=None; r.override_request=None
        r.supervisor_generation='g-current'; r.admission_state='open'; r.backend_port=18081
        r.record={'pid':7,'identity':{'created':'fixture'},'ready':True,'model':MODEL,'context':200192}
        r.wide_guard=SimpleNamespace(check=Mock()); r.wide_fault=False
        r.child=SimpleNamespace(pid=7,poll=lambda:None); r.identify=lambda _:r.record['identity']
        r._check_health=Mock(); r._backend_idle=Mock(); r._telemetry_gate=Mock()
        r.find_model=lambda _:{'id':MODEL}; r.ensure_loaded=Mock(side_effect=AssertionError('keyed request tried to load'))
        r.stop=Mock(side_effect=lambda:r.acquire('stop'))  # Busy stop must refuse, but invalidate queued work.
        queue=InklingWait(r,probe_interval=.01)
        self.server=SimpleNamespace(runtime=r,request_flow=RequestFlow('g-current'),inkling_wait=queue,
            upstream='http://127.0.0.1:18083/v1',upstream_headers=lambda:{'Content-Type':'application/json'})
        self.entered=threading.Event(); self.finish=threading.Event(); self.calls=[]
        self.server.opener=SimpleNamespace(open=self.upstream)

    def upstream(self,request,timeout):
        self.calls.append(request)
        if len(self.calls)==1:
            self.entered.set()
            if not self.finish.wait(3): raise RuntimeError('fixture deadline')
        return FakeUpstream(b'data: {"choices":[{"delta":{"content":"fixture"}}]}\n\ndata: {"choices":[{"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    def handler(self,n,path='/v1/chat/completions'):
        h=object.__new__(GatewayHandler); h.server=self.server; h.path=path
        h.headers=Message()
        if path.startswith('/v1/'): h.headers['X-Watson-Retry-Key']=f'synthetic-fixture-{n:03d}'
        h._validate_request=Mock(); h._body=lambda:{'model':MODEL,'stream':True}
        h._json=Mock(); h._error=Mock(); h.send_response=Mock(); h.send_header=Mock(); h.end_headers=Mock()
        h.connection=SimpleNamespace(calls=0,queued=threading.Event(),gone=threading.Event(),settimeout=lambda _:None)
        h.wfile=BytesIO()
        return h

    @staticmethod
    def client_gone(sock):
        sock.calls+=1
        if sock.calls==2: sock.queued.set()
        return sock.gone.is_set()

    def test_fifo_duplicate_cancelled_client_and_busy_stop(self):
        for action in ('finish','disconnect','stop'):
            with self.subTest(action=action):
                self.setUp()
                threads=[]
                def launch(h):
                    t=threading.Thread(target=h.do_POST,daemon=True); threads.append(t); t.start(); return t
                with patch('local_stack.gateway.prepare_chat',side_effect=lambda body,model:body), \
                     patch('local_stack.gateway.client_gone',side_effect=self.client_gone), \
                     patch('local_stack.gateway.listener_process',return_value={'pid':7,'identity':{'created':'fixture'}}):
                    a,b=self.handler(1),self.handler(2)
                    try:
                        launch(a); self.assertTrue(self.entered.wait(1))
                        t=launch(b); self.assertTrue(b.connection.queued.wait(1))
                        duplicate=self.handler(2); duplicate.do_POST()
                        self.assertIn('Duplicate',str(duplicate._error.call_args.args[0]))
                        self.assertEqual(len(self.calls),1)
                        self.assertEqual(b.send_response.call_count,0)
                        if action=='disconnect': b.connection.gone.set()
                        if action=='stop':
                            stop=self.handler(3,'/control/stop'); stop.do_POST(); stop._error.assert_called_once()
                        if action!='finish':
                            t.join(1); self.assertFalse(t.is_alive()); self.assertTrue(self.runtime.lock.locked())
                            self.assertEqual(b._error.call_args.args[0].status,409)
                    finally:
                        self.finish.set()
                        for t in threads: t.join(3)
                self.assertFalse(any(t.is_alive() for t in threads)); self.assertFalse(self.runtime.lock.locked())
                self.assertEqual(len(self.calls),2 if action=='finish' else 1)
                self.assertIn(b'[DONE]',a.wfile.getvalue())
                self.assertEqual(b'[DONE]' in b.wfile.getvalue(),action=='finish')
                self.assertEqual(self.runtime.wide_guard.check.call_count,4 if action=='finish' else 2)
                for request in self.calls:
                    self.assertNotIn('x-watson-retry-key',{k.lower() for k in request.headers})
                    self.assertNotIn(b'synthetic-fixture',request.data)

    def test_wide_pressure_refusal_never_dispatches_and_releases(self):
        self.runtime.wide_guard.check.side_effect=StackError('Fixture reserve refusal',503)
        handler=self.handler(42)
        with patch('local_stack.gateway.prepare_chat',side_effect=lambda body,model:body), \
             patch('local_stack.gateway.client_gone',side_effect=self.client_gone):
            handler.do_POST()
        self.assertEqual(handler._error.call_args.args[0].status,503)
        self.assertEqual(self.calls,[])
        self.assertFalse(self.runtime.lock.locked())
        self.runtime.ensure_loaded.assert_not_called()


class FakeUpstream(BytesIO):
    status=200
    headers={'Content-Type':'text/event-stream'}

    def isclosed(self):
        return self.tell()==len(self.getvalue())

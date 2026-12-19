"""Loopback wire qualification of keyed 200K streaming with an inert upstream."""
import http.client
import json
from io import BytesIO
import os
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from local_stack.gateway import GatewayServer
from local_stack.runtime import ModelRuntime

MODEL='inkling2-mini-long'
KEY='inference-fixture-'+('X'*32)
DONE=b'data: [DONE]\n\n'

class FixtureResponse(BytesIO):
    status=200
    headers={'Content-Type':'text/event-stream'}
    def isclosed(self):return self.tell()==len(self.getvalue())

class InklingWireTests(unittest.TestCase):
    def test_one_slot_early_headers_overlap_and_retry(self):
        runtime=object.__new__(ModelRuntime)
        runtime.state_lock=threading.RLock();runtime.lock=threading.Lock();runtime.operation=None;runtime.override_request=None
        runtime.supervisor_generation='g-fixture'; runtime.admission_state='open'; runtime.backend_port=18081
        identity={'created':'synthetic'}
        runtime.record={'pid':7,'identity':identity,'ready':True,'model':MODEL,'context':200192}
        runtime.child=SimpleNamespace(pid=7,poll=lambda:None);runtime.identify=lambda _:identity
        runtime.wide_guard=SimpleNamespace(check=Mock());runtime.wide_fault=False
        runtime._check_health=Mock();runtime._backend_idle=Mock();runtime._telemetry_gate=Mock()
        runtime.find_model=lambda m:{'id':m,'input':['text'],'max_output_tokens':10000}
        runtime.ensure_loaded=Mock(side_effect=AssertionError('Keyed work must not load a model'))
        first_dispatch=threading.Event(); release_first=threading.Event();second_dispatch=threading.Event()
        once=[]
        def opener(request,timeout):
            once.append(request);self.assertEqual(timeout,1200)
            if len(once)==1:
                first_dispatch.set()
                if not release_first.wait(6):raise TimeoutError('synthetic wait')
            else:second_dispatch.set()
            self.assertTrue(runtime.lock.locked())
            return FixtureResponse(b'data: {"choices":[{"index":0,"delta":{"content":"MAPLE"},"finish_reason":null}]}\n\n'
                                   b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'+DONE)
        def req(server, name):
            connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=8)
            connection.request('POST','/v1/chat/completions',json.dumps({'model':MODEL,'messages':[{'role':'user','content':'fixture'}],'stream':True}),{'Authorization':'Bearer '+KEY,'Content-Type':'application/json','X-Watson-Retry-Key':name})
            return connection
        answer={}; waiter_enter=threading.Event(); original_verify=threading.Event(); conns=[]
        with patch.dict(os.environ, {'LITELLM_MASTER_KEY':'synthetic-upstream-only'}, clear=True), \
             patch('local_stack.gateway.listener_process',return_value={'pid':7,'identity':identity}):
            with GatewayServer(('127.0.0.1',0),runtime,inference_key=KEY,control_key='control-fixture',opener=SimpleNamespace(open=opener)) as server:
                # Observe entrance to the real queue, not merely that the client sent bytes.
                orig=server.inkling_wait._client
                def watch(probe):
                    value=orig(probe)
                    if threading.current_thread().name!=answer.get('first_handler') and original_verify.is_set():waiter_enter.set()
                    return value
                def capture_open(*args,**kwargs):
                    if len(once)==0:answer['first_handler']=threading.current_thread().name
                    return opener(*args,**kwargs)
                server.inkling_wait._client=watch;server.opener=SimpleNamespace(open=capture_open)
                serve=threading.Thread(target=server.serve_forever,daemon=True);serve.start()
                try:
                    a=req(server,'inkling-wire-fixture-A');conns.append(a)
                    if not first_dispatch.wait(2):
                        refused=a.getresponse();self.fail((refused.status,refused.read(250)))
                    ra=a.getresponse()
                    self.assertEqual(ra.status,200);self.assertEqual(ra.getheader('Content-Type'),'text/event-stream')
                    self.assertFalse(release_first.is_set());self.assertEqual(ra.readline(),b': watson waiting for upstream\n')
                    original_verify.set()
                    b=req(server,'inkling-wire-fixture-B');conns.append(b)
                    self.assertTrue(waiter_enter.wait(2));self.assertFalse(second_dispatch.is_set())
                    # Confirm B's key entered admission before sending the duplicate.
                    from hashlib import sha256
                    digest=sha256(b'inkling-wire-fixture-B').digest()
                    rendezvous=server.inkling_wait._cv
                    with rendezvous:
                        self.assertTrue(rendezvous.wait_for(lambda:digest in server.inkling_wait._seen,timeout=1))
                    duplicate=req(server,'inkling-wire-fixture-B');conns.append(duplicate)
                    rd=duplicate.getresponse();self.assertEqual(rd.status,409);self.assertIn(b'Duplicate',rd.read())
                    self.assertEqual(len(once),1);self.assertTrue(runtime.lock.locked())
                    release_first.set();self.assertIn(DONE,ra.read())
                    self.assertTrue(second_dispatch.wait(2));rb=b.getresponse();self.assertEqual(rb.status,200);self.assertIn(DONE,rb.read())
                    self.assertEqual(len(once),2);self.assertFalse(runtime.lock.locked())
                    self.assertTrue(all('x-watson-retry-key' not in {k.lower() for k in r.headers} for r in once))
                    self.assertEqual(runtime.wide_guard.check.call_count,4)
                finally:
                    release_first.set()
                    for c in conns:c.close()
                    server.shutdown();serve.join(3)

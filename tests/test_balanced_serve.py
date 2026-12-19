import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
import json

with patch.object(sys,'path',[str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'),*sys.path]):
    api=importlib.import_module('balanced_serve')

class ForwardTests(unittest.TestCase):
    def test_context_overflow_refused_before_any_proxy_request(self):
        native=Mock(context=8192); native.prompt.ids.return_value=[0]*8000
        route=Mock(assert_owned=Mock(), headers={})
        route.prepare_request.side_effect=lambda row:row
        worker=api.Routed(route,api.Counted(native))
        with patch.object(api.http.client,'HTTPConnection') as conn, self.assertRaises(ValueError) as error:
            worker.infer('fixture',cap=256,timeout=180)
        self.assertIn('verified context',str(error.exception))
        conn.assert_not_called()
        native.infer.assert_not_called()

    def test_prefers_fallback_with_extra_cushion_and_does_not_load(self):
        import time
        observed=dict(at=time.time(),ram_mib=6800,vram_mib=15000)
        load=Mock(side_effect=lambda path,tier,budget: ({'budget':budget},{},{}))
        margin={4608:None,4352:1900,4096:2050}
        def project(source, observed):
            value=margin[source['budget']]
            if value is None: raise RuntimeError('Projected physical headroom is below the ring trial cushion.')
            return {'projected_ram_mib':value,'projected_vram_mib':1700}
        self.assertEqual(api.choose_rung(observed,load,project)[0],4096)
        self.assertEqual([call.args[-1] for call in load.call_args_list],[4608,4352,4096])

    def test_guard_and_proxy_faults_are_distinct_and_sanitized(self):
        engine=Mock(guard=Mock(reason='private native detail',summary=Mock(return_value=(4,2300,1600,'private native detail'))))
        routed=Mock(assert_proxy_owned=Mock())
        self.assertEqual(api.runtime_fault(engine,None,None,routed).code,'native_guard')
        self.assertEqual(api.guard_evidence(engine),dict(available=True,fault=True,samples=4,min_ram_mib=2300,min_vram_mib=1600))
        engine.guard.reason=None; engine.process.poll.return_value=None
        back=Mock(worker_failed=True,fault_code='proxy_status',fault_http_status=502)
        got=api.runtime_fault(engine,back,None,routed)
        self.assertEqual((got.code,got.http_status),('proxy_status',502))

    def chain(self,alter=None,called=True):
        route=Mock(headers={'Authorization':'Bearer internal'},assert_owned=Mock()); route.prepare_request.side_effect=lambda row:row
        backend=Mock(calls=0,last=(65,8,0)); worker=api.Routed(route,backend)
        wire=Mock(); conn=Mock(return_value=wire)
        reply={'model':api.MODEL,'choices':[{'message':{'content':'answer'},'finish_reason':'stop'}],
               'usage':{'prompt_tokens':65,'completion_tokens':8}}
        if alter: alter(reply)
        def read():
            if called: backend.calls+=1
            return Mock(status=200,read=Mock(return_value=json.dumps(reply).encode()))
        wire.getresponse.side_effect=read
        return worker,route,wire,conn

    def test_requires_exactly_one_native_traversal_and_binds_usage(self):
        for mutate,called in ((None,False),(lambda r:r.update(model='another'),True),
                              (lambda r:r['usage'].update(completion_tokens=12),True)):
            worker,_,wire,conn=self.chain(mutate,called)
            with patch.object(api.http.client,'HTTPConnection',conn),self.assertRaises(RuntimeError):
                worker.infer('hello',cap=256,timeout=180)
            wire.close.assert_called_once()

    def test_forward_uses_only_internal_loopback_route_and_internal_headers(self):
        worker,route,wire,conn=self.chain()
        with patch.object(api.http.client,'HTTPConnection',conn):
            row=worker.infer('hello',cap=256,timeout=180)
        self.assertEqual(row,dict(prompt_actual=65,completion=8,reused=0,finish='stop',text='answer'))
        conn.assert_called_once_with('127.0.0.1',18483,timeout=188)
        self.assertEqual(wire.request.call_args.args[:2],('POST','/v1/chat/completions'))
        self.assertEqual(wire.request.call_args.kwargs['headers'],dict(route.headers))
        self.assertEqual(route.assert_owned.call_count,2)

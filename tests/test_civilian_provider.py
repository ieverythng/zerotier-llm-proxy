import http.client
import json
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from local_stack.civilian_measure import EXPECTED, QUESTION
from local_stack.civilian_provider import CAP, MODEL, probe_endpoint, desktop_probe


class OneShotProvider(unittest.TestCase):
    def setUp(self):
        self.infer=Mock(return_value=dict(text=EXPECTED,prompt_actual=37,reused=0,completion=6,finish='stop'))
        self.body=dict(model=MODEL,stream=True,max_tokens=CAP,temperature=0,messages=[{'role':'user','content':QUESTION}])

    def post(self, endpoint, body, **headers):
        conn=http.client.HTTPConnection('127.0.0.1',endpoint.server_port,timeout=5)
        try:
            h={'Authorization':'Bearer '+endpoint.key,'Content-Type':'application/json',**headers}
            conn.request('POST','/v1/chat/completions',json.dumps(body),h);rsp=conn.getresponse();return rsp.status,rsp.read()
        finally:conn.close()

    def test_only_one_authenticated_fixed_request_can_generate(self):
        with probe_endpoint(self.infer) as end:
            for change in (dict(tools=[]),dict(model='watson'),dict(max_tokens=1024),dict(messages=[]),dict(stream=False)):
                self.assertEqual(self.post(end,{**self.body,**change})[0],400)
            self.assertEqual(self.post(end,self.body,Authorization='Bearer wrong')[0],401)
            self.infer.assert_not_called()
            code,wire=self.post(end,self.body);self.assertEqual(code,200);self.assertIn(EXPECTED.encode(),wire);self.assertIn(b'[DONE]',wire)
            self.assertEqual(self.post(end,self.body)[0],409)
        self.infer.assert_called_once_with(QUESTION,cap=CAP,timeout=20)

    def test_owner_guard_rejects_bad_memory_and_expired_native_instance(self):
        import time
        from unittest.mock import patch
        from local_stack.civilian_provider import check_resident
        e=Mock(vision=False,context=8192,chunk=512,instance_id='one',ready='READY 8192',
               info='INFO engine=strata-q4-lite-serve-0 arch=qwen4exp_q4_lite backend=cuda model=Qwen4-35B-A3B-Compact.strata chunk=512 images=0 spec=off loop=0')
        e.process.poll.return_value=None;e.guard.reason=None
        ok=lambda:dict(at=time.time(),ram_mib=3000,vram_mib=1000)
        with patch('local_stack.civilian_provider.desktop_probe') as client:
            with self.assertRaises(RuntimeError):check_resident(e,32,lambda:{**ok(),'vram_mib':895})
            with self.assertRaises(ValueError):check_resident(e,31,ok)
            client.assert_not_called();e.infer.assert_not_called()
            def expire(infer,_):
                e.instance_id='two';return infer(QUESTION,cap=CAP,timeout=20)
            client.side_effect=expire
            with self.assertRaisesRegex(RuntimeError,'owner'):check_resident(e,32,ok)
            e.infer.assert_not_called()

    def test_failure_consumes_slot_without_sending_data_or_done(self):
        self.infer.side_effect=RuntimeError('sensitive native diagnostic')
        with probe_endpoint(self.infer) as end:
            for hdr in ({'Host':'external.invalid'}, {'Origin':'https://external.invalid'}):
                self.assertEqual(self.post(end,self.body,**hdr)[0],403)
            self.assertEqual(self.post(end,self.body),(503,b''));self.assertIsNone(end.expected_usage)
            self.assertEqual(self.post(end,self.body)[0],409)
        self.infer.assert_called_once()

    def test_installed_desktop_adapter_selects_and_calls_isolated_model(self):
        from pathlib import Path
        if not (Path(os.environ.get('LOCALAPPDATA',''))/'Programs/DeepSeek Harness/DeepSeek Harness.exe').is_file():
            self.skipTest('packaged DSH Desktop unavailable')
        self.infer.return_value['reused']=5
        result=desktop_probe(self.infer,8192)
        self.infer.assert_called_once_with(QUESTION,cap=CAP,timeout=20)
        self.assertEqual((result['fresh_input'],result['actual_output'],result['total_tokens']),(32,6,43))

    def test_child_timeout_is_scrubbed_and_never_retried(self):
        marker = 'fixture-stderr-not-for-display'
        with patch.dict(os.environ, {'LOCALAPPDATA':'fixture-app-data','USERPROFILE':'fixture-profile',
                                     'CIVILIAN_ONE_USE':'fixture-not-the-issued-bearer','HTTPS_PROXY':'fixture-proxy'}), \
                patch('local_stack.civilian_provider.Path.is_file',return_value=True), \
                patch('local_stack.civilian_provider.subprocess.run',side_effect=subprocess.TimeoutExpired(
                    'fixture executable',40,output=marker,stderr=marker)) as child:
            with self.assertRaisesRegex(RuntimeError,'no retry or fallback') as failure:
                desktop_probe(self.infer,8192)
        self.assertNotIn(marker,str(failure.exception))
        self.assertTrue(failure.exception.__suppress_context__)
        child.assert_called_once()
        self.assertLessEqual(child.call_args.kwargs['env'].keys(), {'SystemRoot','TEMP','TMP','ELECTRON_RUN_AS_NODE'})
        self.assertEqual(child.call_args.kwargs['env']['ELECTRON_RUN_AS_NODE'],'1')
        self.infer.assert_not_called()

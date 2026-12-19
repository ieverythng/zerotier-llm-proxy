import os
import importlib
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

with patch.object(sys,'path',[str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'),*sys.path]):
    api=importlib.import_module('compact_serve')
    http=importlib.import_module('compact_http')
    importlib.import_module('managed_compact_ram')


def chat(**kwargs):
    data=dict(model=http.MODEL,messages=[dict(role='system',content='System fixture'),
        dict(role='user',content='First fixture'),dict(role='assistant',content='Previous fixture'),
        dict(role='user',content='Latest fixture')])
    return http.parse(json.dumps(data|kwargs).encode())


from bench import DATA as native_data
from compact_publisher import ROOT as publisher_root

history = api.f.bc.OUT/api.f.RECEIPT


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class CompactServingTests(unittest.TestCase):
    def test_disconnect_or_drain_at_final_native_send_is_not_a_worker_fault(self):
        from compact_daily_vision import DailyEngine
        for draining in (True,False):
            worker=object.__new__(DailyEngine);worker.prompt=Mock();worker.prompt.ids.return_value=[0]*34
            worker.context=http.CONTEXT
            state={'cancelled':False}
            def enter_send(*args,**kwargs):
                state['cancelled']=True
                worker._send('GEN 1 fake',time.monotonic()+2)
            worker.infer=enter_send
            s=SimpleNamespace(worker=worker,lock=threading.Lock(),check=Mock(),deadline=time.monotonic()+10,faulted=False)
            override=SimpleNamespace(lock=threading.Lock(),active=None,result=None)
            save=Mock();d=api.Dispatcher(s,'generation',save,lambda:draining and state['cancelled'],override)
            with patch.object(api.f.FrontierEngine,'_send') as send:
                with self.assertRaises(http.OwnerDraining if draining else http.ClientGone):
                    d(chat(),'closing',client_open=lambda:draining or not state['cancelled'])
                send.assert_not_called();save.assert_not_called()
                self.assertIsNone(override.active);self.assertIsNone(worker.before_generate);self.assertFalse(s.faulted)
                worker._send('GEN 1 next',123)
                send.assert_called_once_with('GEN 1 next',123)

    def test_long_history_is_agent_only_and_half_size_without_truncation(self):
        rows=[dict(role='user',content='item '+str(i)) for i in range(513)]
        for n in (257,303,512):
            self.assertEqual(chat(model=http.AGENT_MODEL,messages=rows[:n],watson_long_history=True).messages,rows[:n])
            with self.assertRaises(http.InvalidRequest):chat(model=http.AGENT_MODEL,messages=rows[:n])
            with self.assertRaises(http.InvalidRequest):chat(messages=rows[:n],watson_long_history=True)
        for bad in (rows,rows[:256],rows[:302]+[dict(role='user',content='a'*1048576)],
                    rows[:302]+[dict(role='tool',tool_call_id='orphan',content='no')]):
            with self.assertRaises(http.InvalidRequest):chat(model=http.AGENT_MODEL,messages=bad,watson_long_history=True)

    def test_temporary_windows_reader_contention_only_retries_publication(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(api,'STATE',Path(tmp)):
            old={'generation':'one','state':'ready'}
            api.atomic('state',old)
            new={'generation':'one','state':'draining'}
            real=Path.replace
            locked=PermissionError('destination being read');locked.winerror=5
            def replace(p,dest):
                self.assertEqual(api.info(),old)
                if attempt.call_count<3:raise locked
                return real(p,dest)
            with patch.object(Path,'replace',autospec=True,side_effect=replace) as attempt:
                api.atomic('state',new)
                self.assertEqual(attempt.call_count,3)
            self.assertEqual(api.info(),new)
            with patch.object(Path,'replace',side_effect=locked) as attempt, self.assertRaises(PermissionError):
                try:api.atomic('state',old)
                finally:self.assertLessEqual(attempt.call_count,10)
            self.assertEqual(api.info(),new)

    def test_disconnect_in_serial_backlog_is_not_later_dispatched(self):
        from http.client import HTTPConnection
        import socket
        bearer='x'*48
        calls=[]; entered=threading.Event(); release=threading.Event()
        def fake(request, ident):
            calls.append(request.messages[-1]['content'])
            if len(calls)==1:
                entered.set(); release.wait(5)
            return dict(text='OK',prompt_actual=40,completion=1,reused=0,finish='stop')
        with http.create_frontend(fake,bearer,lambda:False,port=0) as srv:
            def submit(label):
                conn=HTTPConnection('127.0.0.1',srv.server_port,timeout=6)
                conn.request('POST','/v1/chat/completions',json.dumps(dict(model=http.MODEL,
                    messages=[dict(role='user',content=label)])),headers={'Authorization':'Bearer '+bearer,'Content-Type':'application/json'})
                return conn
            worker=threading.Thread(target=srv.serve_forever,daemon=True); worker.start()
            try:
                first=submit('first');self.assertTrue(entered.wait(2))
                second=submit('cancelled');second.sock.shutdown(socket.SHUT_WR);second.close()
                release.set();self.assertEqual(first.getresponse().status,200);first.close()
                third=submit('fresh');self.assertEqual(third.getresponse().status,200);third.close()
                self.assertEqual(calls,['first','fresh']);self.assertFalse(srv.worker_failed)
            finally:
                release.set();srv.shutdown();worker.join(3)

    def test_preflight_reports_host_change_even_with_ample_memory(self):
        bc = api.f.bc
        prior=dict(ram_mib=6013.6,vram_mib=14962); end=dict(min_ram=2375.5,min_vram=1192)
        with patch.object(api.f, 'historical', return_value=(prior,end)), \
             patch.object(api, 'qualified_receipt', side_effect=ValueError('fixture mismatch')), \
             patch.object(api, 'info', return_value={}), \
             patch('managed_compact_ram.cold_floor', return_value=None), \
             patch.object(bc, 'host_facts', return_value={'driver':'not-qualified'}), \
             patch.object(bc, 'StackLifecycle'), patch.object(bc, 'require_stopped'), \
             patch.object(bc, 'sample', return_value=dict(at=time.time(),ram_mib=9000,vram_mib=15500)), \
             patch.object(api, 'owned', return_value=False), patch.object(api, 'port_open', return_value=False), \
             patch.object(api, 'listener_process', return_value=None), patch.object(bc, 'ArtifactSnapshot') as snapshot:
            result = api.preflight()
            self.assertFalse(result['passed'])
            self.assertIn('host or native runtime', ' '.join(result['blockers']))
            snapshot.assert_not_called()

    def test_displayed_cold_threshold_matches_guard(self):
        require_local(self, history/'events.jsonl', history/'cpu-vision/engine-100352-512-1.stderr.log')
        prior, end = api.f.historical(api.f.bc.OUT/api.f.RECEIPT)
        minimum = api.f.startup_requirements(prior, end, api.CONTEXT)
        ram, vram = minimum['minimum_ram_mib'], minimum['minimum_vram_mib']
        self.assertAlmostEqual(ram, 7547.6)
        self.assertEqual(vram, 14962)
        self.assertGreaterEqual(api.f.startup_gate(dict(at=time.time(), ram_mib=ram, vram_mib=vram), prior, end, api.CONTEXT)['modelled_ram_floor_mib'], 1536)
        for r,v in ((ram-1,vram),(ram,vram-1)):
            with self.assertRaises(RuntimeError):
                api.f.startup_gate(dict(at=time.time(), ram_mib=r, vram_mib=v), prior, end, api.CONTEXT)

    def test_role_replay_and_binary_effort_use_real_template(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja')
        p=http.ChatPrompt(); request=chat(reasoning_effort='high')
        ids=p.ids(request.messages,thinking=request.thinking)
        wire=p.tokenizer.decode(ids,skip_special_tokens=False)
        for role,text in (('system','System fixture'),('user','First fixture'),('assistant','Previous fixture'),('user','Latest fixture')):
            self.assertIn(f'<|im_start|>{role}\n',wire)
            self.assertIn(text,wire)
        self.assertEqual(ids,p.ids(request.messages,thinking=chat(reasoning_effort='low').thinking))
        self.assertNotEqual(ids,p.ids(request.messages,thinking=chat(reasoning_effort='off').thinking))
        for kwargs in (dict(tools=[{}]),dict(reasoning_effort='high',enable_thinking=False),
                       dict(messages=[dict(role='tool',content='x')]),dict(messages=[dict(role='user',content='<think>')])):
            with self.assertRaises(http.InvalidRequest):chat(**kwargs)

    def test_agent_replay_preserves_unicode_formatting_as_data(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja', publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        p=http.ChatPrompt();text='Join 👩\u200d💻; RTL \u2067مرحبا\u2069; terminal \x1b[0m.'
        req=chat(model=http.AGENT_MODEL,messages=[dict(role='user',content=text)])
        self.assertEqual(req.messages[0]['content'],text)
        wire=p.tokenizer.decode(p.ids(req),skip_special_tokens=False)
        self.assertIn(text,wire)
        scaffold=[i for i in p.ids(req) if i>=http.publisher().num_base_tokens]
        for literal in ('<|im_start|>','<|im_end|>','<think>','<tool_call>'):
            ids=p.ids(chat(model=http.AGENT_MODEL,messages=[dict(role='user',content=literal)]))
            self.assertEqual([i for i in ids if i>=http.publisher().num_base_tokens],scaffold)
            self.assertIn(literal,p.tokenizer.decode(ids,skip_special_tokens=True))
        with self.assertRaises(http.InvalidRequest):chat(model=http.AGENT_MODEL,messages=[dict(role='user',content='\ud800')])

    def test_thinking_tokens_never_leak_into_visible_answer(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja')
        p=http.ChatPrompt(); p.ids('fixture',thinking=True)
        t=p.tokenizer
        self.assertEqual(p.text(t.encode('private</think>visible',add_special_tokens=False).ids),'visible')
        self.assertEqual(p.text(t.encode('private',add_special_tokens=False).ids),'')

    def test_latest_user_only_png_and_buffered_sse_usage(self):
        import base64
        url='data:image/png;base64,'+base64.b64encode(http.f.color_png((255,0,0))).decode()
        message=dict(role='user',content=[dict(type='image_url',image_url=dict(url=url)),dict(type='text',text='color?')])
        request=chat(messages=[message],stream=True,stream_options={'include_usage':True})
        self.assertIsNotNone(request.image)
        with self.assertRaises(http.InvalidRequest):chat(messages=[message,dict(role='user',content='later')])
        result=dict(prompt_actual=42,completion=8,reused=0,text='RED',finish='stop')
        body=http.completion(result,request,'fixture'); frames=list(http.sse(body,True))
        self.assertEqual((frames[0]['model'],frames[-1]['usage']['total_tokens']),(http.MODEL,50))
        self.assertEqual(frames[1]['choices'][0]['finish_reason'],'stop')

    def test_agent_visual_turn_retains_png_when_tool_result_is_last(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja', publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        import base64
        png = http.f.color_png((0,0,255))
        image = dict(type='image_url',image_url={'url':'data:image/png;base64,'+base64.b64encode(png).decode()})
        first = dict(role='user',content=[image,dict(type='text',text='Read the color and the fixture.')])
        call = dict(type='function',id='call_fixture',function=dict(name='read_fixture',arguments='{}'))
        follow = [dict(role='assistant',content=None,tool_calls=[call]),dict(role='tool',tool_call_id=call['id'],content='The fixture says PINE34.')]
        replay = chat(model=http.AGENT_MODEL,messages=[first,*follow])
        self.assertIsNotNone(replay.image)
        self.assertEqual([x['role'] for x in replay.messages],['user','assistant','tool'])
        prompt = http.ChatPrompt(); ids = prompt.ids(replay)
        wire = prompt.tokenizer.decode(ids,skip_special_tokens=False)
        self.assertEqual(wire.count('<|image_pad|>'),1)
        self.assertIn('PINE34',wire)
        later = chat(model=http.AGENT_MODEL,messages=[first,*follow,dict(role='user',content='Recall that image.')])
        self.assertEqual(prompt.tokenizer.decode(prompt.ids(later),skip_special_tokens=False).count('<|image_pad|>'),1)
        with self.assertRaises(http.InvalidRequest):chat(model=http.AGENT_MODEL,messages=[first,*follow,first])

    def test_agent_accepts_normal_still_images_in_history_without_cropping(self):
        import base64, io
        for fmt, mime in [('PNG','png'),('JPEG','jpeg'),('WEBP','webp')]:
            with self.subTest(fmt=fmt):
                source=http.Image.new('RGBA' if fmt=='PNG' else 'RGB',(560,626),'red')
                buf=io.BytesIO();source.save(buf,format=fmt)
                url='data:image/'+mime+';base64,'+base64.b64encode(buf.getvalue()).decode()
                first=dict(role='user',content=[dict(type='image_url',image_url={'url':url})]); later=dict(role='user',content='Recall the color.')
                req=chat(model=http.AGENT_MODEL,messages=[first,later]);self.assertEqual(req.messages[0]['content'],[{'type':'image'}]);self.assertEqual(req.messages[1],later)
                with http.Image.open(io.BytesIO(req.image)) as out:
                    self.assertEqual((out.size,out.mode),((128,128),'RGB'));self.assertEqual(out.getpixel((0,64)),(255,255,255));self.assertGreater(out.getpixel((64,64))[0],240);self.assertLess(out.getpixel((64,64))[1],16)

    def test_receipt_counts_only_and_context_refusal_never_dispatches(self):
        worker=SimpleNamespace(context=http.CONTEXT,prompt=Mock(),instance_id='instance',infer=Mock())
        worker.infer.return_value=dict(prompt_ids=34,prompt_actual=34,reused=2,completion=6,text='secret result',finish='stop',first_token_s=1.2,prefill_ms=1180.5,decode_ms=60.5)
        save=Mock()
        with tempfile.TemporaryDirectory() as tmp:
            s=SimpleNamespace(worker=worker,lock=threading.Lock(),folder=Path(tmp),check=Mock(),deadline=time.monotonic()+10)
            d=api.Dispatcher(s,'generation',save,lambda:False)
            worker.prompt.ids.return_value=[0]*(http.TARGET+1)
            with self.assertRaises(http.ContextRefusal):d(chat(),'id')
            worker.infer.assert_not_called();save.assert_not_called()
            worker.prompt.ids.return_value=[0]*34
            with self.assertRaisesRegex(http.ContextRefusal,'disconnected'):
                d(chat(),'gone',client_open=lambda:False)
            worker.infer.assert_not_called();save.assert_not_called()
            d(chat(reasoning_effort='high'),'id')
            self.assertEqual(save.call_args.args[0]['completed_calls'],1)
            d(chat(reasoning_effort='high'),'id2')
        saved=save.call_args.args[0]
        self.assertEqual(saved['completed_calls'],2)
        self.assertEqual((saved['thinking'],saved['actual_input'],saved['actual_output'],saved['reused_input']),(True,34,6,2))
        self.assertEqual((saved['native_first_token_s'],saved['native_prefill_ms'],saved['native_decode_ms']),(1.2,1180.5,60.5))
        self.assertGreaterEqual(saved['queue_wait_s'],0)
        self.assertNotIn('secret',json.dumps(saved)); self.assertNotIn('fixture',json.dumps(saved))

    def test_generation_stop_never_targets_replacement(self):
        old='00000000-0000-0000-0000-000000000001'; new='00000000-0000-0000-0000-000000000002'
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(api,STATE=Path(tmp),info=Mock(return_value={'generation':new,'state':'ready'}),owned=Mock(return_value=True)):
            with self.assertRaises(RuntimeError):api.request_stop(old)
            self.assertEqual(list(Path(tmp).iterdir()),[])
            api.request_stop(new)
            self.assertTrue((Path(tmp)/('stop-'+new)).is_file())

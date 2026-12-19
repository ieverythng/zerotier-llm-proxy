import os
import importlib
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import io
import time

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    api=importlib.import_module('compact_http')


def tool(name='read_notice'):
    return {'type':'function','function':{'name':name,'parameters':{'type':'object','additionalProperties':False,
        'required':['code'],'properties':{'code':{'type':'string'},'value':{'anyOf':[{'type':'integer'},{'type':'null'}]}}}}}


def request(**extra):
    body=dict(model=api.AGENT_MODEL,messages=[{'role':'user','content':'Read the notice.'}],tools=[tool()])
    return api.parse(json.dumps(body|extra).encode())


def frame(name='read_notice', args=(('code','true'),('value','12'))):
    return '<tool_call>\n<function='+name+'>\n'+''.join(f'<parameter={key}>\n{v}\n</parameter>\n' for key,v in args)+'</function>\n</tool_call>'


from bench import DATA as native_data
from compact_publisher import ROOT as publisher_root


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class ToolServeTests(unittest.TestCase):
    def test_many_schemas_and_catalog_no_simple_regression(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja', publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        definitions=[tool('tool_'+str(i)) for i in range(128)]
        req=request(tools=definitions)
        self.assertEqual(len(req.validators),128)
        p=api.ChatPrompt(); rendered=p.tokenizer.decode(p.ids(req),skip_special_tokens=False)
        self.assertIn('tool_0',rendered); self.assertIn('tool_127',rendered)
        self.assertEqual([x['id'] for x in api.catalog()['data']],[api.MODEL,api.AGENT_MODEL])
        with self.assertRaises(api.InvalidRequest):request(model=api.MODEL)
        with self.assertRaises(api.InvalidRequest):request(tools=definitions+[tool('overflow')])

    def test_non_strict_calls_leave_argument_validation_to_the_tool_owner(self):
        spec=tool();spec['function']['parameters']['properties']['code']['pattern']='^ok$'
        req=request(tools=[spec]);native=frame(args=(('code','not-ok'),('value','not-an-integer')))
        _,calls=api.parse_output(native,req.validators,req.choice,req.parallel,'stop')
        self.assertEqual(json.loads(calls[0]['function']['arguments']),{'code':'not-ok','value':'not-an-integer'})

    def test_pattern_named_argument_is_data_but_strict_regex_constraint_is_rejected(self):
        spec=tool();spec['function']['strict']=True
        params=spec['function']['parameters']
        params['required']=['pattern']
        params['properties']['pattern']={'type':'string','minLength':1}
        req=request(tools=[spec])
        _,calls=api.parse_output(frame(args=(('pattern','^.*$'),)),req.validators,req.choice,req.parallel,'stop')
        self.assertEqual(json.loads(calls[0]['function']['arguments']),{'pattern':'^.*$'})
        for constraint in ({'pattern':'^(a+)+$'}, {'items':{'pattern':'x'}},
                           {'dependentSchemas':{'pattern':{'$ref':'https://example.invalid/schema'}}},
                           {'properties':{'pattern':{'pattern':'x'}}}):
            with self.subTest(constraint=constraint),self.assertRaises(api.InvalidRequest):
                request(tools=[tool() | {'function': spec['function'] | {'parameters': params | constraint}}])

    def test_real_native_delimiters_survive_and_emit_openai_calls(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja', publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        req=request(); p=api.ChatPrompt(); p.ids(req)
        native=frame()
        tokens=p.tokenizer.encode(native,add_special_tokens=False).ids
        self.assertEqual(p.text(tokens),native)
        body=api.completion(dict(prompt_actual=200,completion=len(tokens),reused=0,finish='stop',text=native,agent_output_ids=tokens),req,'fixture')
        choice=body['choices'][0]; call=choice['message']['tool_calls'][0]
        self.assertEqual((body['model'],choice['finish_reason']),(api.AGENT_MODEL,'tool_calls'))
        self.assertEqual(json.loads(call['function']['arguments']),{'code':'true','value':12})
        self.assertEqual(list(api.sse(body,True))[0]['choices'][0]['delta']['tool_calls'][0]['index'],0)

    def test_parallel_option_does_not_rewrite_the_publisher_prompt(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja', publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        p=api.ChatPrompt()
        for thinking in (False,True):
            default=p.ids(request(),thinking=thinking)
            for parallel in (False,True):
                self.assertEqual(p.ids(request(parallel_tool_calls=parallel),thinking=thinking),default)

    def test_default_completion_translates_two_distinct_native_frames(self):
        require_local(self, publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        native='\n'.join(frame(args=(('code',key),)) for key in ('A','B'))
        tokens=api.publisher().tokenize_segment(native,allow_special=True)
        result=api.completion(dict(prompt_actual=200,completion=len(tokens),reused=0,finish='stop',text=native,agent_output_ids=tokens),request(),'test')
        choice=result['choices'][0];calls=choice['message']['tool_calls']
        self.assertEqual(choice['finish_reason'],'tool_calls')
        self.assertEqual([json.loads(call['function']['arguments']) for call in calls],[{'code':'A'},{'code':'B'}])
        self.assertEqual(len({call['id'] for call in calls}),2)

    def test_historical_tool_arguments_and_results_render_without_reordering(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja', publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        call={'id':'call_first','type':'function','function':{'name':'read_notice','arguments':'{"code":"MAPLE"}'}}
        history=[dict(role='developer',content='Demo developer'),dict(role='user',content='Read notice'),
                 dict(role='assistant',content=None,tool_calls=[call]),dict(role='tool',tool_call_id='call_first',content='Room 7')]
        req=request(messages=history,enable_thinking=False)
        p=api.ChatPrompt(); rendered=p.tokenizer.decode(p.ids(req),skip_special_tokens=False)
        for text in ('Demo developer','<function=read_notice>','<parameter=code>','MAPLE','<|im_start|>tool\nRoom 7'):
            self.assertIn(text,rendered)
        with self.assertRaises(api.InvalidRequest):request(messages=history[:-1])
        with self.assertRaises(api.InvalidRequest):request(messages=history[:-1]+[history[-1]|dict(tool_call_id='other')])
        literal=request(messages=[dict(role='user',content='<think>')]);self.assertIn('<think>',p.tokenizer.decode(p.ids(literal),skip_special_tokens=True))

    def test_result_arrival_order_is_not_call_identity(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja', publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        calls=[dict(id=k,type='function',function=dict(name='read_notice',arguments='{"code":"MAPLE"}')) for k in ('call_a','call_b')]
        prefix=[dict(role='user',content='Read both'),dict(role='assistant',content=None,tool_calls=calls)]
        results=[dict(role='tool',tool_call_id=c['id'],content=c['id']+' value') for c in calls]
        prompt=api.ChatPrompt()
        ordered=request(messages=prefix+results); reversed_=request(messages=prefix+results[::-1])
        self.assertEqual([x['tool_call_id'] for x in reversed_.messages[-2:]],['call_b','call_a'])
        self.assertEqual(prompt.ids(ordered),prompt.ids(reversed_))
        for bad in ([results[0]]*2,[results[0]], [results[0],results[1]|dict(tool_call_id='call_z')]):
            with self.assertRaises(api.InvalidRequest):request(messages=prefix+bad)

    def test_invalid_tool_output_does_not_latch_owner(self):
        require_local(self, publisher_root/'encoding_qwen4.py', publisher_root/'tokenization_qwen4.py', publisher_root/'tokenizer_config.json', publisher_root/'tiktoken.model')
        data=json.dumps(dict(model=api.AGENT_MODEL,messages=[dict(role='user',content='Demo')],tools=[tool()])).encode()
        handler=object.__new__(api.Handler)
        import socket
        handler.connection,peer=socket.socketpair()
        self.addCleanup(handler.connection.close);self.addCleanup(peer.close)
        handler._check=Mock(); handler._reply=Mock()
        handler.headers=Mock();handler.headers.get_all.side_effect=lambda k: [str(len(data))] if k=='Content-Length' else ['application/json']
        handler.headers.get_content_type.return_value='application/json'
        handler.rfile=io.BytesIO(data);handler._read_deadline=time.monotonic()+5;handler._read_timer=Mock()
        handler.server=SimpleNamespace(worker_failed=False,stopping=lambda:False,recheck_client=False,dispatch=lambda *a:
            dict(prompt_actual=200,completion=20,reused=0,finish='length',text=frame(),agent_output_ids=api.publisher().tokenize_segment(frame(),allow_special=True)))
        handler.do_POST()
        self.assertEqual(handler._reply.call_args.args[0],502)
        self.assertEqual(handler._reply.call_args.args[1]['error']['code'],'compact_tool_truncated')
        self.assertFalse(handler.server.worker_failed)
        self.assertNotIn('read_notice',str(handler._reply.call_args))

    def test_unavailable_name_is_preserved_for_executor_not_repaired(self):
        req=request();native=frame('never_registered',(('code','007'),))+frame()
        _,calls=api.parse_output(native,req.validators,req.choice,req.parallel,'stop')
        self.assertEqual([x['function']['name'] for x in calls],['never_registered','read_notice'])
        self.assertEqual(json.loads(calls[0]['function']['arguments']),{'code':'007'})

    def test_protocol_refusals_have_closed_sanitized_reasons(self):
        req=request()
        strict=tool();strict['function']['strict']=True
        strict_req=request(tools=[strict])
        cases=(('partial_markup','<tool_ca','stop',req),('truncated',frame(),'length',req),
               ('tools_disabled',frame(),'stop',request(tool_choice='none')),
               ('output_limit','x'*(256*1024)+frame(),'stop',req),
               ('frame_syntax',frame().replace('\n','\r\n'),'stop',req),
               ('call_limit',frame()*2,'stop',request(parallel_tool_calls=False)),
               ('unknown_tool',frame('private_tool_name'),'stop',strict_req),
               ('parameter_syntax',frame(args=(('code','x'),('code','y'))),'stop',req),
               ('unsafe_argument',frame(args=(('code','private <think>'),)),'stop',req),
               ('schema_mismatch',frame(args=(('code','x'),('value','private text'))),'stop',strict_req))
        for reason,text,finish,chat in cases:
            with self.subTest(reason=reason):
                with self.assertRaises(api.ToolOutputError) as caught:
                    api.parse_output(text,chat.validators,chat.choice,chat.parallel,finish)
                self.assertEqual(getattr(caught.exception,'reason',None),reason)
                self.assertNotIn('private',str(caught.exception))

    def test_invalid_native_markup_never_returns_partial_calls(self):
        spec=tool();spec['function']['strict']=True
        req=request(tools=[spec])
        for result,finish in ((frame()[:-8],'stop'),(frame('unknown'),'stop'),(frame(),'length'),
                              (frame(args=(('code','x'),('code','y'))),'stop'),
                              (frame(args=(('code','x'),('value','wrong'))),'stop'),
                              (frame()+frame('unknown'),'stop')):
            with self.subTest(finish=finish), self.assertRaises(api.ToolOutputError):
                api.parse_output(result,req.validators,req.choice,req.parallel,finish)
        spec['function']['parameters']['properties']['code']={'$ref':'https://example.invalid/schema'}
        with self.assertRaises(api.InvalidRequest):request(tools=[spec])

import importlib
import json
import os
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    chain = importlib.import_module('balanced_proxy_chain')


@unittest.skipUnless(os.environ.get('BALANCED_SYNTHETIC_PROXIES') == '1', 'explicit reserved-port smoke only')
class BalancedSyntheticProxyTests(unittest.TestCase):
    def test_exact_chat_over_pinned_proxies(self):
        key=secrets.token_urlsafe(32)
        seen=[]

        class Server(ThreadingHTTPServer):
            allow_reuse_address=False
            def server_bind(self):
                self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                super().server_bind()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                if self.path!='/v1/chat/completions' or self.headers.get('Authorization')!='Bearer '+key:
                    self.send_error(403)
                    return
                payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                seen.append(payload.get('model'))
                if payload.get('model')!=chain.MODEL:
                    self.send_error(400)
                    return
                body=json.dumps(dict(id='chatcmpl-fixture',object='chat.completion',created=1,
                    model=chain.MODEL,choices=[dict(index=0,message=dict(role='assistant',content='MAPLE-472'),finish_reason='stop')],
                    usage=dict(prompt_tokens=5,completion_tokens=4,total_tokens=9))).encode()
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers(); self.wfile.write(body)

        ports=(18481,*chain.PORTS)
        self.assertFalse(any(chain.port_open(p) for p in ports),'reserved ports not initially free')
        with Server(('127.0.0.1',18481),Handler) as backend:
            worker=threading.Thread(target=backend.serve_forever,daemon=True)
            worker.start()
            try:
                with chain.proxy_chain(key) as route:
                    route.assert_owned()
                    body=route.prepare_request(dict(model=chain.MODEL,messages=[dict(role='user',content='Synthetic')]))
                    req=chain.urllib.request.Request(route.url,headers=dict(route.headers),data=json.dumps(body).encode())
                    try:
                        with chain.HTTP.open(req,timeout=10) as res:
                            result=json.load(res)
                    except chain.urllib.error.HTTPError as error:
                        self.fail(f'proxy Chat returned HTTP {error.code}')
                    self.assertEqual((result['object'],result['model']),('chat.completion',chain.MODEL))
                    self.assertEqual(result['choices'][0]['message']['content'],'MAPLE-472')
                    self.assertEqual(result['choices'][0]['finish_reason'],'stop')
                    self.assertEqual(seen,[chain.MODEL])
            finally:
                backend.shutdown(); worker.join(3)
        self.assertFalse(any(chain.port_open(p) for p in ports),'reserved ports not released')


class BalancedProxyTests(unittest.TestCase):
    def test_exact_chat_envelope_refuses_tools_routing_and_storage(self):
        base = dict(model=chain.MODEL, messages=[dict(role='user', content='Synthetic')])
        self.assertEqual(chain.prepare_request(base | dict(max_completion_tokens=17)),
                         base | dict(max_tokens=17, stream=False))
        for extra in (dict(model='*'), dict(api_base='https://invalid'), dict(tools=[]), dict(store=True),
                      dict(messages=[dict(role='tool',content='x')]), dict(max_tokens=True),
                      dict(max_tokens=257), dict(stream='true')):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                chain.prepare_request(base | extra)

    def test_config_has_one_fixed_deployment_and_env_only_credentials(self):
        config = chain.litellm_config()
        self.assertEqual(config['model_list'], [dict(model_name=chain.MODEL, litellm_params=dict(
            model='openai/'+chain.MODEL, api_base='http://127.0.0.1:18481/v1',
            api_key='os.environ/BALANCED_BACKEND_KEY'))])
        self.assertFalse(config['litellm_settings']['telemetry'])
        self.assertEqual(config['router_settings']['num_retries'],0)
        self.assertTrue(config['general_settings']['disable_spend_logs'])

    def test_listener_must_be_owned_descendant_before_any_probe(self):
        worker=dict(pid=21,identity={'created':'21'})
        launcher=dict(pid=20,identity={'created':'20'})
        job=SimpleNamespace(contains=lambda entry: entry==worker)
        with patch.object(chain,'listener_process',return_value=worker), patch.object(chain,'verified_descendant',return_value=False), patch.object(chain,'_probe') as probe:
            with self.assertRaises(RuntimeError):
                chain._wait_ready(Mock(poll=Mock(return_value=None)),launcher,18482,chain.LITELLM_URL+'/models',{},job,float('inf'))
            probe.assert_not_called()
        with patch.object(chain,'listener_process',return_value=worker), patch.object(chain,'verified_descendant',return_value=True):
            self.assertEqual(chain._assert_listener(18482,launcher,job),worker)

    def test_owned_launch_order_and_mock_two_hop_contract(self):
        events,children,environments=[],[],{}
        launcher=SimpleNamespace(assign=lambda child: events.append(('assign',child.pid)),
                                 close=lambda: events.append(('close',)))
        cfg={}
        def commands(path):
            cfg.update(json.loads(path.read_text(encoding='utf-8')))
            return [([sys.executable],port,url) for port,url in
                    ((18482,chain.LITELLM_URL+'/models'),(18483,'http://127.0.0.1:18483/health'))]
        def popen(argv,**kwargs):
            pid=len(children)+1
            self.assertEqual(kwargs['creationflags']&4,4)
            children.append(SimpleNamespace(pid=pid,poll=lambda:None,wait=lambda timeout:events.append(('wait',pid))))
            environments[pid]=kwargs['env']
            events.append(('spawn',pid))
            return children[-1]
        backend_key='synthetic-key-not-for-live-use'
        with patch.multiple(chain,port_open=lambda port:False,listener_process=lambda port:None,
                            _secure=Mock(),_commands=commands,WindowsJob=lambda:launcher,
                            process_identity=lambda pid:{'created':str(pid)},
                            _wait_ready=lambda child,*_:{'pid':child.pid+100},
                            _assert_listener=lambda port,launch,job:{'pid':launch['pid']+100},
                            resume_windows_process=lambda pid:events.append(('resume',pid))), patch.object(chain.subprocess,'Popen',side_effect=popen):
            with chain.proxy_chain(backend_key) as route:
                self.assertEqual(route.url,chain.HEADROOM_URL)
                self.assertNotIn(route.headers['Authorization'],repr(route))
                route.assert_owned()
                head=environments[2]
                lite=environments[1]
                self.assertEqual(head['HEADROOM_PROXY_TOKEN'],route.headers['x-headroom-proxy-token'])
                self.assertEqual(head['OPENAI_TARGET_API_URL'],chain.LITELLM_URL)
                auth=json.loads(head['OPENAI_TARGET_API_HEADERS'])
                self.assertEqual(auth['Authorization'],'Bearer '+lite['LITELLM_MASTER_KEY'])
                backend=cfg['model_list'][0]['litellm_params']
                self.assertEqual(backend['api_base'],chain.BACKEND_URL)
                self.assertEqual('Bearer '+lite[backend['api_key'].split('/',1)[1]],'Bearer '+backend_key)
                self.assertNotIn('BALANCED_BACKEND_KEY',head)
            with self.assertRaises(RuntimeError):
                route.assert_owned()
        self.assertEqual(events,[('spawn',1),('assign',1),('resume',1),('spawn',2),('assign',2),('resume',2),('close',),('wait',2),('wait',1)])

    def test_busy_port_rejects_before_launch(self):
        with patch.object(chain,'port_open',return_value=True), patch.object(chain,'WindowsJob') as job:
            with self.assertRaises(RuntimeError), chain.proxy_chain('synthetic-key-not-for-live-use'):
                self.fail('unexpected yield')
            job.assert_not_called()

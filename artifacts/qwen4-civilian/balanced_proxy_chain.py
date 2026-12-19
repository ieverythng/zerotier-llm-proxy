"""Private fixed stock Balanced proxy pair; caller owns ingress and backend."""

from contextlib import contextmanager
from dataclasses import dataclass, field
import getpass
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from types import MappingProxyType
import urllib.error
import urllib.request

from local_stack.runtime import listener_process, process_identity, verified_descendant
from scripts.windows.local_model_supervisor import HTTP, WindowsJob, isolated_environment, port_open, resume_windows_process

MODEL = 'qwen4-balanced-stock'
BACKEND_URL = 'http://127.0.0.1:18481/v1'
LITELLM_URL = 'http://127.0.0.1:18482/v1'
HEADROOM_URL = 'http://127.0.0.1:18483/v1/chat/completions'
PORTS = (18482, 18483)
_ROOT = Path(__file__).resolve().parents[2]
_HOST = _ROOT.parents[2] if _ROOT.parent.name == 'worktrees' and _ROOT.parent.parent.name == '.agents' else _ROOT
_DEPS = _HOST/'.runtime/local-model-deps'
# No external Python socket connects/DNS. Loopback sockets remain necessary for
# the fixed targets and Uvicorn/asyncio's own local IPC. Not an OS firewall.
_LOCAL_ONLY = '''import sys

def require_local(event, args):
    if event == 'socket.getaddrinfo' and args[0] not in (None, '', '127.0.0.1', 'localhost', '::1'):
        raise PermissionError('DNS outside the local proxy is disabled')
    if event == 'socket.connect':
        address = args[1]
        if not isinstance(address, tuple) or address[0] not in ('127.0.0.1', '::1'):
            raise PermissionError('Socket egress outside loopback is disabled')
sys.addaudithook(require_local)
'''


def litellm_config():
    return dict(model_list=[dict(model_name=MODEL, litellm_params=dict(
        model='openai/'+MODEL, api_base=BACKEND_URL, api_key='os.environ/BALANCED_BACKEND_KEY'))],
        litellm_settings=dict(drop_params=False, request_timeout=1200, set_verbose=False, telemetry=False),
        router_settings=dict(num_retries=0, stream_timeout=1200),
        general_settings=dict(master_key='os.environ/LITELLM_MASTER_KEY', disable_spend_logs=True))


def prepare_request(payload):
    """Strict text Chat envelope; never forward caller routing or tool fields."""
    if type(payload) is not dict or set(payload)-{'model','messages','max_tokens','max_completion_tokens','stream','store'}:
        raise ValueError('Only fixed local text Chat fields are allowed.')
    if payload.get('model')!=MODEL or payload.get('store',False) is not False or type(payload.get('stream',False)) is not bool:
        raise ValueError('Unknown model or invalid Chat option.')
    messages=payload.get('messages')
    if (type(messages) is not list or not 1<=len(messages)<=256 or any(type(m) is not dict
            or set(m)!={'role','content'} or m['role'] not in ('system','user','assistant')
            or type(m['content']) is not str for m in messages)):
        raise ValueError('Only plain text Chat messages are allowed.')
    if 'max_tokens' in payload and 'max_completion_tokens' in payload:
        raise ValueError('Specify only one output ceiling.')
    cap=payload.get('max_tokens',payload.get('max_completion_tokens',256))
    if type(cap) is not int or not 1<=cap<=256:
        raise ValueError('Output ceiling must be 1–256.')
    return dict(model=MODEL,messages=[dict(m) for m in messages],max_tokens=cap,stream=payload.get('stream',False))


@dataclass(frozen=True)
class ProxyRoute:
    url: str
    headers: object = field(repr=False)
    _verify: object = field(repr=False)

    def assert_owned(self):
        self._verify()

    @staticmethod
    def prepare_request(payload):
        return prepare_request(payload)


def _commands(config):
    lite = str(_DEPS/'litellm1.110.2/Scripts/python.exe')
    head = str(_DEPS/'headroom0.45.0/Scripts/python.exe')
    return (
        ([lite,'-I','-X','utf8','-B','-c',_LOCAL_ONLY+'from litellm_cli.main import proxy_server; proxy_server()',
          '--config',str(config),'--host','127.0.0.1','--port','18482'], 18482, LITELLM_URL+'/models'),
        ([head,'-I','-X','utf8','-B','-c',_LOCAL_ONLY+'from headroom.cli.main import main; main()',
          'proxy','--host','127.0.0.1','--port','18483','--mode','token','--no-cache','--stateless',
          '--no-subscription-tracking','--no-telemetry','--no-memory-tools','--no-memory-context',
          '--no-learn','--disable-kompress','--disable-kompress-fallback','--no-code-aware',
          '--retry-max-attempts','1','--request-timeout-seconds','1200'], 18483, 'http://127.0.0.1:18483/health'),
    )


def _environment(folder):
    env=isolated_environment()
    private={'HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'}
    return {**{k:v for k,v in env.items() if k.upper() not in private},
            **{name:str(folder) for name in private}, 'HEADROOM_OFFLINE':'1',
            'LITELLM_LOCAL_MODEL_COST_MAP':'True','NO_PROXY':'127.0.0.1,localhost,::1'}


def _secure(folder):
    domain=os.environ.get('USERDOMAIN') or '.'
    account=domain+'\\'+getpass.getuser()
    result=subprocess.run(['icacls.exe',str(folder),'/inheritance:r','/grant:r',account+':(OI)(CI)(F)',
                           '/grant:r','SYSTEM:(OI)(CI)(F)'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          timeout=5,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('Private proxy directory ACL could not be established.')


def _assert_listener(port, launcher, job):
    worker=listener_process(port)
    if worker is None:
        return None
    if not verified_descendant(worker,launcher) or not job.contains(worker) or listener_process(port)!=worker:
        raise RuntimeError('Proxy port belongs to an unverified process.')
    return worker


def _probe(url, headers):
    request=urllib.request.Request(url,headers=headers)
    with HTTP.open(request,timeout=2) as response:
        if response.status!=200:
            raise ValueError('Unexpected readiness status.')
        payload=response.read(65537)
        if len(payload)>65536:
            raise ValueError('Readiness payload too large.')
        return json.loads(payload)


def _wait_ready(child, launcher, port, url, headers, job, deadline):
    while time.monotonic()<deadline:
        if child.poll() is not None:
            raise RuntimeError('Owned proxy exited before readiness.')
        worker=_assert_listener(port,launcher,job)
        if worker:
            try:
                observed=_probe(url,headers)
                ready=(isinstance(observed,dict) and
                       (isinstance(observed.get('data'),list) and [r.get('id') for r in observed['data'] if isinstance(r,dict)]==[MODEL]
                        if port==18482 else observed.get('status') in ('ok','healthy')))
            except (OSError,ValueError,TypeError):
                ready=False
            if ready and _assert_listener(port,launcher,job)==worker:
                return worker
        time.sleep(.15)
    raise RuntimeError('Proxy readiness expired; no route exposed.')


@contextmanager
def proxy_chain(backend_key):
    """Launch two Windows loopback proxies; yielded route is valid only in scope.

    Front door must authenticate independently, use prepare_request and forward
    only the dedicated headers. Upstream output uses standard OpenAI Chat JSON
    or SSE. Headroom's loopback token exemption makes this an internal pair, not
    a security boundary against other local processes.
    """
    if os.name!='nt':
        raise RuntimeError('Windows process ownership is required.')
    if (not isinstance(backend_key,str) or not 16<=len(backend_key)<=512
            or not backend_key.isascii() or any(not 33<=ord(c)<=126 for c in backend_key)):
        raise ValueError('Invalid backend credential format.')
    if any(port_open(port) or listener_process(port) is not None for port in PORTS):
        raise RuntimeError('A dedicated proxy port is already in use; nothing replaced.')
    lite_key='sk-'+secrets.token_urlsafe(48)
    head_token=secrets.token_urlsafe(48)
    authorization={'Authorization':'Bearer '+lite_key}
    headers=MappingProxyType({**authorization,'x-headroom-proxy-token':head_token,'Content-Type':'application/json'})
    records=[]; children=[]; active=False
    with tempfile.TemporaryDirectory(prefix='watson-balanced-proxy-') as tmp:
        folder=Path(tmp).resolve()
        _secure(folder)
        config=folder/'litellm.yaml'  # JSON is a safe, secret-free YAML subset.
        with config.open('x',encoding='utf-8') as output:
            json.dump(litellm_config(),output)
        env=_environment(folder)
        commands=_commands(config)
        if any(not Path(argv[0]).is_file() for argv,_,_ in commands):
            raise RuntimeError('Pinned local proxy interpreters are unavailable.')
        job=WindowsJob()
        try:
            for argv,port,url in commands:
                extra=({'BALANCED_BACKEND_KEY':backend_key,'LITELLM_MASTER_KEY':lite_key} if port==18482 else
                       {'HEADROOM_PROXY_TOKEN':head_token,'OPENAI_TARGET_API_URL':LITELLM_URL,
                        # Its built-in HEAD health check targets Anthropic, not our verified local LiteLLM.
                        'HEADROOM_SKIP_UPSTREAM_CHECK':'1',
                        'OPENAI_TARGET_API_HEADERS':json.dumps(authorization)})
                child=subprocess.Popen(argv,env={**env,**extra},cwd=folder,stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW|0x00000004)
                children.append(child)
                job.assign(child)
                identity=process_identity(child.pid)
                if not identity:
                    raise RuntimeError('Could not establish suspended proxy identity.')
                launcher={'pid':child.pid,'identity':identity}
                resume_windows_process(child.pid)
                worker=_wait_ready(child,launcher,port,url,authorization if port==18482 else {},job,time.monotonic()+60)
                records.append((child,launcher,port,worker))
            active=True

            def verify():
                if not active or any(child.poll() is not None or _assert_listener(port,launcher,job)!=worker
                                     for child,launcher,port,worker in records):
                    raise RuntimeError('Proxy scope or listener ownership no longer verified.')
            verify()
            yield ProxyRoute(HEADROOM_URL,headers,verify)
        finally:
            active=False
            job.close()
            deadline=time.monotonic()+10
            for child in reversed(children):
                try:
                    child.wait(timeout=max(0,deadline-time.monotonic()))
                except subprocess.TimeoutExpired:
                    raise RuntimeError('Owned proxy exit could not be confirmed.') from None
            while children and any(listener_process(port) is not None or port_open(port) for port in PORTS):
                if time.monotonic()>=deadline:
                    raise RuntimeError('Proxy ports did not clear; no unknown listener was terminated.')
                time.sleep(.1)

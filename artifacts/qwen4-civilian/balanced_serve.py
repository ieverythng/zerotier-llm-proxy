"""Owner-controlled loopback Balanced stack for an authenticated SSH/ZeroTier client."""
import argparse
from contextlib import contextmanager, ExitStack, nullcontext
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parent))
import balanced_console as bc
import balanced_mixed_mode as mixed_mode
from balanced_http import MODEL, ContextRefusal, RuntimeFault, create_backend
from balanced_flow import Activity
from local_stack.civilian_admission import require_memory
from math import isfinite
from balanced_proxy_chain import proxy_chain,_secure
from bench import Engine
from scripts.windows.local_model_supervisor import SupervisorLock
from local_stack.runtime import process_identity

STATE=bc.HOST/'.runtime/local-balanced-owner'
TOKEN=bc.HOST/'.runtime/local-stack/inference.token'
LIFETIME=8*3600
FRONT=18441


def note(data):
    p=STATE/'state.tmp'; p.write_text(json.dumps(data),encoding='utf-8'); p.replace(STATE/'state.json')


def info():
    try:
        data=json.loads((STATE/'state.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'state':'stopped'}
    return data


def owned(rec):
    return bool(rec.get('pid') and rec.get('identity') and process_identity(rec['pid'])==rec['identity'])


class Counted:
    def __init__(self, worker, activity=None): self.worker=worker; self.activity=activity; self.calls=0; self.last=None
    def validate_context(self, text, *, cap, thinking):
        if len(self.worker.prompt.ids(text, thinking=thinking)) + cap > self.worker.context - 32:
            raise ContextRefusal('Prompt plus output budget exceeds the verified context.')

    def infer(self,text,**kwargs):
        with self.activity.operation('native_active') if self.activity else nullcontext():
            data=self.worker.infer(text,**kwargs)
        self.last=(data['prompt_actual'],data['completion'],data['reused']); self.calls+=1
        return data


class Routed:
    def __init__(self, route, backend, activity=None): self.route=route; self.backend=backend; self.activity=activity

    def assert_proxy_owned(self):
        try: self.route.assert_owned()
        except Exception: raise RuntimeFault('proxy_ownership') from None
    def infer(self,text,*,cap,timeout,thinking=False):
        self.backend.validate_context(text,cap=cap,thinking=thinking)
        self.assert_proxy_owned()
        with self.activity.operation('active') if self.activity else nullcontext():
            return self._forward(text,cap,timeout)
    def _forward(self,text,cap,timeout):
        payload=self.route.prepare_request(dict(model=MODEL,messages=[{'role':'user','content':text}],max_tokens=cap,stream=False))
        n=self.backend.calls
        conn=http.client.HTTPConnection('127.0.0.1',18483,timeout=timeout+8)
        try:
            conn.request('POST','/v1/chat/completions',json.dumps(payload).encode('utf-8'),headers=dict(self.route.headers))
            resp=conn.getresponse(); raw=resp.read(131073)
            if resp.status!=200: raise RuntimeFault('proxy_status', resp.status)
            if len(raw)>131072: raise RuntimeFault('proxy_envelope')
            data=json.loads(raw); self.assert_proxy_owned()
            if data['model']!=MODEL or self.backend.calls!=n+1: raise RuntimeFault('proxy_traversal')
            row=data['choices'][0]; usage=data['usage']; actual,out,reused=self.backend.last
            if actual!=usage['prompt_tokens'] or out!=usage['completion_tokens']: raise RuntimeFault('proxy_token_accounting')
            return dict(text=row['message']['content'],finish=row['finish_reason'],prompt_actual=actual,completion=out,reused=reused)
        except TimeoutError:
            raise RuntimeFault('proxy_timeout') from None
        except (OSError, http.client.HTTPException):
            raise RuntimeFault('proxy_transport') from None
        except (KeyError, ValueError, TypeError, IndexError):
            raise RuntimeFault('proxy_envelope') from None
        finally:
            conn.close()


def choose_rung(observed, load, project):
    require_memory(observed,startup=True)
    ordinary_fallback = None
    for budget in range(bc.BUDGET,2047,-256):
        source,conditions,_ = load(bc.SOURCE,'Balanced',budget)
        try: projection=project(source,observed)
        except RuntimeError as exc:
            if str(exc) != 'Projected physical headroom is below the ring trial cushion.': raise
            continue
        extra = projection['projected_ram_mib'] >= 2048
        choice = (budget,source,conditions,projection,extra)
        if budget==bc.BUDGET or extra: return choice
        if ordinary_fallback is None: ordinary_fallback=choice
    if ordinary_fallback is not None: return ordinary_fallback
    raise RuntimeError('No verified Balanced rung meets the startup reserve.')


def guard_evidence(engine):
    if engine is None or engine.guard is None: return None
    try: count,ram,vram,fault=engine.guard.summary()
    except Exception: return {'available':False}
    evidence={'available':type(count) is int and count>0,'fault':bool(fault)}
    if evidence['available']:
        evidence['samples']=count
        for key,value in (('min_ram_mib',ram),('min_vram_mib',vram)):
            if type(value) in (int,float) and 0<=value<=10**12 and isfinite(value): evidence[key]=value
    return evidence


def runtime_fault(engine, back, front, routed):
    if engine.guard.reason: return RuntimeFault('native_guard')
    if engine.process.poll() is not None: return RuntimeFault('native_exited')
    for server, which in ((back,'backend_server'),(front,'frontend_server')):
        if server.worker_failed: return RuntimeFault(getattr(server,'fault_code',which),getattr(server,'fault_http_status',None))
    routed.assert_proxy_owned()
    return None


@contextmanager
def running_server(server):
    with server:
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try: yield server
        finally: server.shutdown(); t.join(timeout=8)


def serve(generation, *, mixed=False):
    if str(uuid.UUID(generation))!=generation: raise ValueError('invalid generation')
    STATE.mkdir(exist_ok=True,parents=True); _secure(STATE)
    with SupervisorLock(STATE):
        record=dict(pid=os.getpid(),identity=process_identity(os.getpid()),generation=generation,model=MODEL,started=time.time())
        engine=None
        evidence=None
        clone=None
        if mixed: record.update(placement_mode=mixed_mode.LABEL,workload_specific=True)
        last_validated=None
        def stage(name,**more):
            note(dict(record,state=name,last_validated_phase=last_validated,guard=guard_evidence(engine),**more))
        phase='preflight';stage(phase)
        try:
            key=TOKEN.read_text(encoding='ascii').strip(); private=secrets.token_urlsafe(48)
            life=bc.StackLifecycle(registry_path=bc.HOST/'config/models.json',state_dir=bc.HOST/'.runtime/local-stack',runtime_root=bc.HOST)
            bc.require_stopped(life.status()); source,conditions,_=bc.load_source(bc.SOURCE,'Balanced',bc.BUDGET)
            files=bc.ArtifactSnapshot(bc.paths()); host=bc.host_facts(); hashes=files.hashes()
            bc.verify_pins(conditions,hashes,host,'Balanced'); last_validated='preflight'
            def reserved(s):
                projected=(mixed_mode.project_mixed(bc.project_start,source,s) if mixed else bc.project_start(source,s)); files.check()
                if mixed: evidence.check_clone(clone)
                if budget!=bc.BUDGET and extra and projected['projected_ram_mib']<2048:
                    raise RuntimeError('Selected fallback RAM cushion no longer verified.')
                if bc.paths()!=files.paths or bc.host_facts()!=host:raise RuntimeError('artifact-or-host-drift')
                observed=bc.sample()
                current=mixed_mode.project_mixed(bc.project_start,source,observed) if mixed else bc.project_start(source,observed)
                if budget!=bc.BUDGET and extra and current['projected_ram_mib']<2048:
                    raise RuntimeError('Selected fallback RAM cushion no longer verified.')
            with ExitStack() as stack:
                phase='proxies';stage(phase);route=stack.enter_context(proxy_chain(private));route.assert_owned()
                last_validated='proxies'; phase='placement_admission'; stage(phase)
                if mixed:
                    budget=mixed_mode.BUDGET
                    source,conditions,_=bc.load_source(bc.SOURCE,'Balanced',budget)
                    evidence=mixed_mode.load_evidence(bc.OUT,source)
                    source=dict(source,min_ram_mib=min(source['min_ram_mib'],evidence.min_ram),
                                min_vram_mib=min(source['min_vram_mib'],evidence.min_vram))
                    projection=mixed_mode.project_mixed(bc.project_start,source,bc.sample())
                    extra=True
                else:
                    # A proxy's cold-start peak may temporarily consume the operating margin.
                    # Wait only for this known refusal, before any native process or API is started.
                    end_wait=time.monotonic()+70
                    while True:
                        observation=bc.sample()
                        record['post_proxy_free_mib']=[round(observation['ram_mib']),observation['vram_mib']]
                        try:
                            budget,source,conditions,projection,extra=choose_rung(observation,bc.load_source,bc.project_start)
                            break
                        except RuntimeError as err:
                            if str(err)!='No verified Balanced rung meets the startup reserve.':raise
                            if time.monotonic()>=end_wait:raise RuntimeFault('insufficient_post_proxy_headroom') from None
                            route.assert_owned();stage(phase);time.sleep(5)
                bc.verify_pins(conditions,hashes,host,'Balanced')
                record.update(tier='Balanced',budget_mib=budget,ring_slots=256,projected_headroom=projection,
                              lowered_budget=budget!=bc.BUDGET,fallback_extra_margin=extra)
                last_validated='placement_admission'
                deadline=time.monotonic()+LIFETIME
                folder=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='watson-balanced-native-')))
                phase='model';stage(phase)
                if mixed:
                    _secure(folder)
                    clone=evidence.create_clone(folder)
                    stack.callback(evidence.check_clone,clone)
                    engine=mixed_mode.MixedEngine(folder,bc.Prompt(),clone=clone,preflight=reserved,deadline=deadline)
                else:
                    engine=Engine(folder,bc.Prompt(),8192,512,False,tier='Balanced',stress_budget_mib=budget,
                        notice_ring_slots=256,notice_preflight=reserved,stress_deadline=deadline)
                stack.enter_context(engine)
                bc.require_stock_ready(engine.info,engine.ready,tier='Balanced',context=8192,chunk=512,vision=False)
                log=bc.bounded_read(folder/'engine-8192-512-0.stderr.log')
                if mixed:
                    record.update(evidence.check_native(engine,log,clone))
                else:
                    disk,backoff=bc.placement(log,budget)
                    gpu=bc.gpu_count({'info':engine.info})
                    if backoff or disk!=source['effective_ssd_experts'] or gpu!=source['vram_experts']:
                        raise RuntimeError('Native placement differs from the selected verified rung.')
                    record.update(vram_experts=gpu,ssd_experts=disk)
                files.check(); last_validated='model'
                activity=Activity(STATE,generation,engine.instance_id)
                counted=Counted(engine,activity);back=stack.enter_context(running_server(create_backend(counted,private)))
                routed=Routed(route,counted,activity)
                phase='smoke';stage(phase)
                result=routed.infer('Reply with the single word HELLO.',cap=256,timeout=180)
                if result['finish']!='stop' or not result['text'].strip(): raise ValueError('empty-smoke')
                record.update(instance=engine.instance_id,port=FRONT,native_smoke_output=result['completion'],expires=time.time()+deadline-time.monotonic())
                last_validated='smoke'; record['native_calls_after_startup']=0
                front=stack.enter_context(running_server(create_backend(routed,key,FRONT)))
                phase='ready';last_validated='ready';stage(phase)
                activity.start()
                refresh=time.monotonic()+15
                stop=STATE/('stop-'+generation)
                while time.monotonic()<deadline and not stop.exists():
                    fault=runtime_fault(engine,back,front,routed)
                    if fault: raise fault
                    activity.heartbeat()
                    if mixed: evidence.check_clone(clone)
                    if time.monotonic()>=refresh or record['native_calls_after_startup']!=counted.calls-1:
                        record['native_calls_after_startup']=counted.calls-1  # aggregate only, never prompts or replies
                        stage('ready'); refresh=time.monotonic()+15
                    time.sleep(2)
                stage('stopping')
        except Exception as exc:
            # Never include upstream messages or payloads; a numeric HTTP status is safe.
            detail=exc.code if isinstance(exc,RuntimeFault) else ('native_guard' if engine and engine.guard and engine.guard.reason else type(exc).__name__)
            status=exc.http_status if isinstance(exc,RuntimeFault) else None
            stage('failed',phase=phase,reason=detail,upstream_http_status=status)
            raise
        else:stage('stopped')


def main():
    cli=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    cli.add_argument('action',choices=['start','owner','status','stop']); cli.add_argument('--generation')
    cli.add_argument('--mixed-placement',action='store_true',help='Opt into exact experimental 3328 MiB mixed placement.')
    args=cli.parse_args()
    if args.mixed_placement and args.action!='start': cli.error('--mixed-placement applies only to start')
    if args.action=='owner':
        serve(args.generation,mixed=mixed_mode.consume_marker(os.environ,args.generation)); return
    rec=info()
    if args.action=='status':
        print(json.dumps({**rec,'owned':owned(rec)}));return
    if args.action=='stop':
        if rec.get('state')!='ready' or not owned(rec):raise RuntimeError('No verified ready Balanced owner.')
        (STATE/('stop-'+str(uuid.UUID(rec['generation'])))).touch(exist_ok=True);print('Stop requested for verified Balanced owner.');return
    if rec.get('state') not in ('failed','stopped') and owned(rec):raise RuntimeError('A verified owner already exists; use -BalancedStatus.')
    generation=str(uuid.uuid4()); child=subprocess.Popen([sys.executable,'-I','-B',str(Path(__file__).resolve()),'owner','--generation',generation],
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        env=mixed_mode.owner_environment(os.environ,generation,args.mixed_placement),
        creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP)
    until=time.monotonic()+420
    while time.monotonic()<until:
        v=info()
        if v.get('generation')==generation and v.get('state')=='ready' and owned(v):print(json.dumps(v));return
        if child.poll() is not None:raise RuntimeError('Balanced owner exited. Use -BalancedStatus for the failed phase.')
        time.sleep(1)
    raise RuntimeError('Startup result uncertain; inspect -BalancedStatus before retrying.')


if __name__=='__main__':main()

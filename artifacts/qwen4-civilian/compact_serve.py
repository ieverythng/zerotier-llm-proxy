"""Opt-in stock Compact owner: authenticated direct-native loopback Chat only."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[2])]  # isolated (-I) entrypoint
from balanced_proxy_chain import _secure
from compact_daily_vision import daily_session, f, qualified_receipt
from compact_http import AGENT_MODEL, ChatPrompt, ClientGone, ContextRefusal, OwnerDraining, MODEL, TARGET, CONTEXT, create_frontend
from jinja2 import TemplateError
from local_stack.runtime import listener_process, process_exit_verified, process_identity
from scripts.windows.local_model_supervisor import SupervisorLock, port_open

STATE=f.bc.HOST/'.runtime/local-compact-owner'
TOKEN=f.bc.HOST/'.runtime/local-stack/inference.token'
PORT=18441


def atomic(name, value):
    p=STATE/(name+'.tmp')
    p.write_text(json.dumps(value,allow_nan=False),encoding='utf-8')
    # A Windows status reader may briefly hold the old file without delete
    # sharing. Keep the old snapshot intact, never resubmit the inference.
    for attempt in range(6):
        try:
            p.replace(STATE/(name+'.json'))
            return
        except PermissionError as exc:
            if attempt==5 or getattr(exc,'winerror',None) not in (5,32):
                raise
            time.sleep(.02)


def info():
    try: return json.loads((STATE/'state.json').read_text(encoding='utf-8'))
    except FileNotFoundError: return {'state':'stopped'}


def owned(rec):
    pid=rec.get('pid'); ident=rec.get('identity')
    return type(pid) is int and pid>0 and bool(ident) and process_identity(pid)==ident


def preflight():
    """Report the existing cold-start gates without locking, launching, or reading credentials."""
    bc = f.bc
    prior, end = f.historical(bc.OUT/f.RECEIPT)
    host = bc.host_facts()
    observed = bc.sample()
    policy = f.startup_requirements(prior, end, CONTEXT, managed_host=host)
    result = dict(advisory=True, context=CONTEXT, available_ram_mib=round(observed['ram_mib'], 1),
                  free_vram_mib=observed['vram_mib'], minimum_ram_mib=round(policy['minimum_ram_mib'], 1),
                  minimum_vram_mib=policy['minimum_vram_mib'], model_started=False, blockers=[])
    terms = ('old_start_ram_mib','old_min_ram_mib','modelled_pinned_ram_displacement_mib','padding_ram_mib',
             'inherited_ram_floor_mib','modelled_reserve_ram_floor_mib')
    result['ram_policy'] = {k:round(policy[k],1) for k in terms}
    result['ram_policy']['basis'] = policy['ram_policy_basis']
    result['ram_policy']['measured_minimum'] = False
    try:
        qualified_receipt(TARGET, host)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        result['blockers'].append('Current host or native runtime does not match qualification. Check GPU driver and pinned receipts before loading.')
    life = bc.StackLifecycle(registry_path=bc.HOST/'config/models.json', state_dir=bc.HOST/'.runtime/local-stack', runtime_root=bc.HOST)
    try:
        bc.require_stopped(life.status())
    except RuntimeError as exc:
        result['blockers'].append(str(exc))
    if owned(info()) or any(port_open(port) or listener_process(port) is not None for port in (PORT, 18481, 18482, 18483)):
        result['blockers'].append('A verified owner or loopback listener is present.')
    try:
        result.update(f.startup_gate(observed, prior, end, CONTEXT, managed_host=host))
    except RuntimeError as exc:
        result['blockers'].append(str(exc))
    result['passed'] = not result['blockers']
    return result


def generation_id(value):
    if not isinstance(value,str) or str(uuid.UUID(value))!=value: raise ValueError('Expected canonical owner generation.')
    return value


def request_stop(expected):
    expected=generation_id(expected)
    record=info()
    if record.get('generation')!=expected or record.get('state')!='ready' or not owned(record):
        raise RuntimeError('No matching verified Compact owner.')
    # A replacement has a different marker, even if ownership changes after this check.
    (STATE/('stop-'+expected)).touch(exist_ok=True)


def request_override(generation, action, request_id):
    generation=generation_id(generation)
    record=info()
    if (record.get('generation')!=generation or record.get('state')!='ready' or not owned(record)
            or listener_process(PORT)!={'pid':record['pid'],'identity':record['identity']}):
        raise RuntimeError('No matching verified Compact owner.')
    override=record.get('override',{})
    if override.get('available') is not True or (action=='abort-inference' and
            (not request_id or override.get('active_request_id')!=request_id)):
        raise RuntimeError('No matching Compact override target.')
    nonce=str(uuid.uuid4()); tmp=STATE/('override-'+nonce+'.tmp')
    intent=dict(action=action,generation=generation,request_id=request_id,nonce=nonce,
                owner_pid=record['pid'],owner_identity=record['identity'],instance=record['instance'])
    marker=STATE/('override-'+generation+'.json')
    try:
        with tmp.open('x',encoding='utf-8') as out: json.dump(intent,out)
        os.rename(tmp,marker)  # On supported Windows, refuse an already pending override.
    finally: tmp.unlink(missing_ok=True)
    return dict(status='submitted',generation=generation,nonce=nonce,native_closed=False,
                message='Submission only; read status for matching override completion. No retry.')


class Override:
    def __init__(self, session, record, draining):
        self.session,self.record,self.draining=session,record,draining
        self.child=session.worker.process
        self.identity=process_identity(self.child.pid)
        self.lock=threading.Lock(); self.active=None; self.result=None; self.failed=False

    def apply(self,intent):
        with self.lock:
            record=self.record; child=self.child
            if (self.draining.is_set() or not self.identity or intent.get('action') not in ('abort-inference','force-stop')
                    or intent.get('generation')!=record['generation'] or intent.get('owner_pid')!=record['pid']
                    or intent.get('owner_identity')!=record['identity'] or intent.get('instance')!=record['instance']
                    or (intent['action']=='abort-inference' and (not self.active or intent.get('request_id')!=self.active))
                    or not owned(record) or listener_process(PORT)!={'pid':record['pid'],'identity':record['identity']}
                    or self.session.worker.process is not child or child.poll() is not None
                    or process_identity(child.pid)!=self.identity):
                return False
            self.draining.set()
            self.result={k:intent[k] for k in ('action','generation','nonce','request_id')}
            self.result.update(status='closing',native_closed=False,stack_closed=False)
            try:
                child.terminate()  # Original child handle only; no PID-based kill or scan.
                child.wait(timeout=10)
                if child.poll() is None: raise RuntimeError('Native child exit not observed.')
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                self.failed=True; self.result['status']='uncertain'; return False
            self.result.update(native_closed=True)
            return True


class Dispatcher:
    def __init__(self, session, generation, save, stopping, override=None):
        self.session=session; self.generation=generation; self.save=save; self.stopping=stopping; self.override=override
        self.calls=0

    def __call__(self, chat, ident, *, client_open=None):
        s=self.session
        queued_at=time.monotonic()
        with s.lock:
            queue_wait_s=time.monotonic()-queued_at
            def guard_dispatch():
                if client_open is not None and not client_open():
                    raise ClientGone('Client disconnected before native dispatch.')
                if self.stopping(): raise OwnerDraining('Owner is draining.')
            guard_dispatch()
            s.check()
            try:
                ids=s.worker.prompt.ids(chat,thinking=chat.thinking)
            except (TemplateError, ValueError, RecursionError):
                raise ContextRefusal('Request not representable by the native chat template.') from None
            n=len(ids); expected=n+(15 if chat.image is not None else 0)
            if not 0<expected<=TARGET or expected+chat.cap+f.MARGIN>s.worker.context:
                raise ContextRefusal('Input exceeds qualified envelope.')
            guard_dispatch()
            path=s.folder/'request.png' if chat.image is not None else None
            try:
                if path is not None: path.write_bytes(chat.image)
                left=s.deadline-time.monotonic()
                if left<=0: raise TimeoutError('Owner TTL expired.')
                if self.override:
                    with self.override.lock:
                        if self.stopping(): raise OwnerDraining('Owner is draining.')
                        self.override.active=ident
                s.worker.before_generate=guard_dispatch
                try:
                    result=s.worker.infer(chat,thinking=chat.thinking,image=path,cap=chat.cap,timeout=min(left,f.TIMEOUT))
                finally:
                    s.worker.before_generate=None
                if self.override:
                    with self.override.lock:
                        self.override.active=None
                        if self.override.result: raise RuntimeError('Inference was overridden.')
                s.check()
                total,out,reused=(result[k] for k in ('prompt_actual','completion','reused'))
                if (any(type(v) is not int for v in (total,out,reused)) or result['prompt_ids']!=n or total!=expected
                        or not 0<=reused<=total or not 0<=out<=chat.cap or result['finish'] not in ('stop','length')
                        or not isinstance(result['text'],str) or (path is not None and (reused!=0 or path.read_bytes()!=chat.image))):
                    raise RuntimeError('Native accounting or image identity unverified.')
                self.calls+=1
                self.save(dict(generation=self.generation,instance=s.worker.instance_id,response_id=ident,completed_calls=self.calls,
                               request_id_sha256=hashlib.sha256(ident.encode()).hexdigest(),
                               model=chat.model,route='direct_native',thinking=chat.thinking,image=path is not None,
                               messages=len(chat.messages),requested_cap=chat.cap,actual_input=total,actual_output=out,
                               reused_input=reused,finish=result['finish'],completed_at=time.time(),
                               queue_wait_s=round(queue_wait_s,4),native_first_token_s=result.get('first_token_s'),
                               native_prefill_ms=result.get('prefill_ms'),native_decode_ms=result.get('decode_ms')))
                return result
            except (ClientGone,OwnerDraining):
                # The native send did not happen. Cleanup still runs below.
                raise
            except BaseException:
                s.faulted=True
                raise
            finally:
                if self.override:
                    with self.override.lock:
                        if self.override.active==ident: self.override.active=None
                if path is not None: path.unlink(missing_ok=True)


def serve(generation):
    generation=generation_id(generation)
    STATE.mkdir(parents=True,exist_ok=True); _secure(STATE)
    with SupervisorLock(STATE):
        record=dict(pid=os.getpid(),generation=generation,model=MODEL,route='direct_native',
                    port=PORT,max_input_tokens=TARGET,max_output_tokens=f.CAP,total_context=CONTEXT,
                    vision='one inline RGB PNG 128x128',reasoning_modes=['off','on'],streaming='buffered')
        record['identity']=process_identity(record['pid'])
        if not record['identity']: raise RuntimeError('Owner process identity missing.')
        def stage(name,**more): atomic('state',dict(record,state=name,**more))
        phase='preflight'; stage(phase)
        override=None
        failure=None
        frontend_drained=False
        try:
            if any(port_open(p) or listener_process(p) is not None for p in (PORT,18481,18482,18483)):
                raise RuntimeError('A serving alternative already owns a required local port.')
            key=TOKEN.read_text(encoding='ascii').strip()
            phase='model'; stage(phase)
            with daily_session(TARGET,prompt_factory=ChatPrompt) as session:
                stop=STATE/('stop-'+generation)
                draining=threading.Event()
                def stopping(): return draining.is_set() or stop.exists() or time.monotonic()>=session.deadline
                override=Override(session,record,draining)
                marker=STATE/('override-'+generation+'.json')
                dispatch=Dispatcher(session,generation,lambda data:atomic('receipt',data),stopping,override)
                with create_frontend(dispatch,key,stopping,PORT,recheck_client=True) as server:
                    thread=threading.Thread(target=server.serve_forever,daemon=True)
                    thread.start()
                    try:
                        if listener_process(PORT)!={'pid':record['pid'],'identity':record['identity']}:
                            raise RuntimeError('Compact listener identity not verified.')
                        record.update(instance=session.worker.instance_id,expires=time.time()+session.deadline-time.monotonic(),
                                      receipt='receipt.json')
                        phase='ready'; previous=None
                        while not stopping():
                            with override.lock:
                                snapshot=dict(available=bool(override.identity),active_request_id=override.active,
                                              abort_unloads_native=True)
                                if snapshot!=previous:
                                    record['override']=snapshot; stage(phase); previous=snapshot
                            if marker.exists():
                                try:
                                    with marker.open('rb') as stream: raw=stream.read(4097)
                                    intent=json.loads(raw) if len(raw)<=4096 else None
                                    if (isinstance(intent,dict) and set(intent)=={'action','generation','request_id','nonce','owner_pid','owner_identity','instance'}):
                                        generation_id(intent['nonce'])
                                        if not override.apply(intent) and override.result is None:
                                            atomic('override-result',dict(status='refused',generation=generation,nonce=intent['nonce'],native_closed=False,stack_closed=False))
                                except (ValueError,TypeError): pass
                                finally: marker.unlink(missing_ok=True)
                            if override.result is not None: break
                            if server.worker_failed or not thread.is_alive() or session.faulted:
                                raise RuntimeError('Compact worker or frontend fault.')
                            if session.lock.acquire(blocking=False):
                                try: session.check()
                                finally: session.lock.release()
                            time.sleep(.2)
                    finally:
                        draining.set()
                        try: stage('draining')
                        finally:
                            server.shutdown()
                            thread.join()
                            frontend_drained=True
                    if server.worker_failed or session.faulted:
                        raise RuntimeError('Unverified request during drain.')
            if listener_process(PORT) is not None or port_open(PORT):
                raise RuntimeError('Compact listener closure unverified.')
        except Exception as exc:
            failure=exc
        if override is not None and override.result is not None:
            result=override.result
            closed=(result['native_closed'] and override.child.poll() is not None and frontend_drained
                    and listener_process(PORT) is None and not port_open(PORT) and owned(record))
            result.update(status=('aborted' if result['action']=='abort-inference' else 'stopped') if closed else 'uncertain',
                          frontend_closed=bool(closed),stack_closed=False)
            atomic('override-result',result)
            if closed:
                stage('stopped',override_result=result)
                return  # The controller still verifies our process has exited.
            if failure is None:
                failure=RuntimeError('Compact override closure unverified.')
        if failure is not None:
            reason_code = {
                'Insufficient conservative Compact startup headroom.': 'startup_headroom',
                'Compact owner, deadline or physical guard failed.': 'runtime_guard',
                'Final zero-SSD or physical guard evidence missing.': 'closure_guard',
                'A serving alternative already owns a required local port.': 'port_occupied',
                'Current host or native runtime does not match qualification.': 'qualification_mismatch',
                'Cold paired pixel smoke did not qualify.': 'pixel_canary',
            }.get(str(failure), 'unclassified')
            stage('failed',phase=phase,reason=type(failure).__name__,reason_code=reason_code)
            raise failure
        else: stage('stopped')


def main():
    cli=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    cli.add_argument('action',choices=('start','status','preflight','stop','owner','abort-inference','force-stop'))
    cli.add_argument('--generation'); cli.add_argument('--request-id')
    args=cli.parse_args()
    if (args.action in ('owner','stop','abort-inference','force-stop'))!=(args.generation is not None):
        cli.error('--generation is required for owner, stop and overrides only.')
    if (args.action=='abort-inference')!=(args.request_id is not None):
        cli.error('--request-id is required only for abort-inference.')
    try:
        if args.action=='preflight':
            result=preflight(); print(json.dumps(result,allow_nan=False)); cli.exit(0 if result['passed'] else 2)
        if args.action=='owner': return serve(args.generation)
        if args.action=='stop':
            request_stop(args.generation); print('Stop requested; admitted call drains normally.'); return
        if args.action in ('abort-inference','force-stop'):
            print(json.dumps(request_override(args.generation,args.action,args.request_id))); return
        record=info()
        if args.action=='status':
            result=record.get('override_result')
            if result:
                record['override_result']={**result,'stack_closed':bool(result['frontend_closed'] and
                    process_exit_verified(record) and listener_process(PORT) is None and not port_open(PORT))}
            else:
                try:
                    last=json.loads((STATE/'override-result.json').read_text(encoding='utf-8'))
                    if last.get('generation')==record.get('generation'): record['override_result']=last
                except (OSError,ValueError): pass
            print(json.dumps({**record,'owned':owned(record)})); return
        if owned(record): raise RuntimeError('A verified Compact owner already exists.')
        generation=str(uuid.uuid4())
        child=subprocess.Popen([sys.executable,'-I','-B',str(Path(__file__).resolve()),'owner','--generation',generation],
                              stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                              creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP)
        until=time.monotonic()+420
        while time.monotonic()<until:
            current=info()
            if current.get('generation')==generation and current.get('state')=='ready' and owned(current):
                print(json.dumps(current));return
            if child.poll() is not None: raise RuntimeError('Compact owner exited before readiness.')
            time.sleep(1)
        raise RuntimeError('Startup result uncertain; inspect status before any retry.')
    except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
        cli.exit(1,f'Compact action refused or failed ({type(exc).__name__}). Inspect sanitized status.\n')


if __name__=='__main__': main()

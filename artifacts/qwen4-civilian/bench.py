"""One-host, stock Qwen4-only civilian benchmark. No sockets or production writes.

Explicit --maintenance is required to stop and restore the owned Watson stack.
The Strata child uses private pipes; there is no listener or imported history.
"""
import argparse
import base64
import ctypes as C
import json
import os
from pathlib import Path
from queue import Queue, Empty
import random
import shutil
import statistics
import subprocess as sp
import sys
import threading
import time
import uuid
from urllib.parse import quote


REPO = Path(__file__).resolve().parents[2]
HOST = REPO
DATA = Path(os.environ.get('WATSON_QWEN_DATA_DIR') or REPO / '.runtime/qwen4-civilian-strata').expanduser().resolve()
ENGINE = DATA / 'engine-0.1.75.1' / 'strata-q4-lite.exe'
PACK = DATA / 'Qwen4-35B-A3B-Compact.strata'
PLE = DATA / 'Qwen4-35B-A3B-PLE-Q4.gguf'
VISION = DATA / 'Qwen4-35B-A3B-Vision.strata'
SYS_SMI = shutil.which('nvidia-smi')
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
from local_stack.lifecycle import StackLifecycle
from local_stack.civilian_admission import reserve_native, require_memory, require_stock_ready
from scripts.windows.local_model_supervisor import WindowsJob, resume_windows_process
from contextlib import ExitStack

def template_environment():
    from jinja2 import Environment, nodes
    from jinja2.ext import Extension

    class Generation(Extension):
        tags = {'generation'}
        def parse(self, parser):
            tag = next(parser.stream)
            body = parser.parse_statements(('name:endgeneration',), drop_needle=True)
            return nodes.CallBlock(self.call_method('emit'), [], [], body).set_lineno(tag.lineno)
        def emit(self, caller):
            return caller()
    return Environment(extensions=[Generation])

def invalid_prompt(message):
    raise ValueError(message)

class Prompt:
    def __init__(self):
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(DATA / 'tokenizer/tokenizer.json'))
        env = template_environment(); env.globals['raise_exception'] = invalid_prompt
        self.template = env.from_string((DATA / 'tokenizer/chat_template.jinja').read_text(encoding='utf-8'))
    def ids(self, content, thinking=False):
        rendered = self.template.render(messages=[{'role':'user','content':content}], tools=[], enable_thinking=thinking,
                                        reasoning_effort='low' if thinking else 'off', add_generation_prompt=True)
        return self.tokenizer.encode(rendered, add_special_tokens=False).ids
    def text(self, ids):
        return self.tokenizer.decode(ids, skip_special_tokens=True).strip()

class Memory(C.Structure):
    _fields_ = [('length', C.c_ulong),('load',C.c_ulong)] + [(n,C.c_ulonglong) for n in ('total','free','page','pagefree','virtual','virtualfree','x')]

def sample():
    started_at = time.time()
    m = Memory(); m.length = C.sizeof(m)
    if not C.windll.kernel32.GlobalMemoryStatusEx(C.byref(m)): raise OSError('free RAM sample failed')
    raw=sp.check_output([SYS_SMI,'--id=0','--query-gpu=memory.free','--format=csv,noheader,nounits'],text=True,timeout=4,creationflags=sp.CREATE_NO_WINDOW)
    return {'at':started_at,'ram_mib':m.free/2**20,'vram_mib':int(raw.strip())}

class Guard:
    def __init__(self, process, events, stop):
        self.process=process; self.events=events; self.stop=stop
        self.reason=None; self.minram=float('inf'); self.minvram=float('inf'); self.n=0
        self.lock=threading.Lock()
    def summary(self):
        with self.lock:
            return self.n,self.minram,self.minvram,self.reason
    def run(self):
        while not self.stop.is_set():
            try:
                s=sample()
                with self.lock:
                    self.n+=1;self.minram=min(s['ram_mib'],self.minram);self.minvram=min(s['vram_mib'],self.minvram)
                require_memory(s)
            except RuntimeError as exc:
                self.reason=str(exc)
            except Exception as exc:
                self.reason=f'resource sampling failed ({type(exc).__name__})'
            if self.reason:
                if self.process.poll() is None: self.process.terminate()
                self.events.put('GUARD '+self.reason);return
            self.stop.wait(.35)

class Engine:
    private_context_trial = False  # Enabled only by the non-serving 16K recall runner.

    def __init__(self, directory, prompt, context, chunk, vision, *, tier='Compact', nvme_trial=False,
                 stress_budget_mib=None, stress_deadline=None, notice_ladder=False, notice_ring_slots=None, notice_preflight=None, workspace_trial=False, compact_frontier=False):
        self.compact_frontier=compact_frontier
        if type(compact_frontier) is not bool or (compact_frontier and not (tier=='Compact' and vision is True and chunk==512 and context in (120832,145408,170496,195584) and callable(notice_preflight) and stress_deadline is not None and time.monotonic()<stress_deadline<=time.monotonic()+10800 and stress_budget_mib is None and notice_ring_slots is None and not any((notice_ladder,nvme_trial,workspace_trial,self.private_context_trial)))):
            raise ValueError('Private Compact requires guarded fixed-rung single-slot CPU vision.')
        ring_trial = notice_ring_slots is not None
        if (ring_trial and (type(notice_ring_slots) is not int or notice_ring_slots not in (256,384) or notice_ladder or type(stress_budget_mib) is not int)) or (ring_trial or compact_frontier) != callable(notice_preflight):
            raise ValueError('Ring comparison requires a fixed slot count, budget and admission callback.')
        self.ring_slots = notice_ring_slots if ring_trial else 256
        self.notice_preflight = notice_preflight
        if (nvme_trial or stress_budget_mib is not None) and tier not in ('Balanced','Ultra'):
            raise ValueError('The NVMe placement trial is for the two heavier stock tiers only.')
        if type(notice_ladder) is not bool or (notice_ladder and type(stress_budget_mib) is not int):
            raise ValueError('The notice ladder requires an explicit positive integral RAM rung.')
        budgets = range(2048,8193,256) if notice_ladder or ring_trial else (1536,2048)
        if stress_budget_mib is not None and (nvme_trial or type(stress_budget_mib) is not int or stress_budget_mib not in budgets or stress_deadline is None):
            raise ValueError('Stress requires an explicit matched RAM budget and tier deadline.')
        if stress_budget_mib is None and stress_deadline is not None and not compact_frontier:
            raise ValueError('A tier deadline is only supported for the stress arms.')
        self.nvme_trial = nvme_trial
        self.stress_budget_mib, self.stress_deadline = stress_budget_mib, stress_deadline
        self._stress_write_failed = False
        if type(workspace_trial) is not bool or (workspace_trial and not (tier=='Balanced' and context==8192 and vision is False and chunk in (128,256,512) and ring_trial and self.ring_slots==256 and stress_budget_mib in range(2048,4609,256))):
            raise ValueError('Decode workspace comparison requires a reserved, measured stock Balanced rung.')
        self.workspace_trial=workspace_trial
        depth = getattr(self,'private_depth_trial',False) is True
        if depth and (not self.private_context_trial or nvme_trial or notice_ladder or workspace_trial):
            raise ValueError('Long-depth trial must use its dedicated guarded launcher.')
        if self.private_context_trial and not (tier=='Balanced' and context in ((16384,32768,65536,81920,100352) if depth else (16384,)) and chunk==512 and vision is False
                and ring_trial and self.ring_slots==256 and stress_budget_mib==2048 and not workspace_trial
                and time.monotonic() < stress_deadline <= time.monotonic()+(10800 if depth else 1800)):
            raise ValueError('Private context trial requires the fixed 16K Balanced rung and bounded deadline.')
        if tier not in ('Compact', 'Balanced', 'Ultra') or (tier != 'Compact' and (vision or (context != 8192 and not self.private_context_trial) or (chunk != 512 and not workspace_trial))):
            raise ValueError('Unsupported stock tier or comparison settings.')
        self.tier = tier
        self.pack = DATA/f'Qwen4-35B-A3B-{tier}.strata'
        self.prompt=prompt;self.context=context; self.chunk=chunk; self.vision=vision; self.directory=directory
        self.stop=threading.Event(); self.events=Queue(); self.process=None; self.guard=None; self.log=None
    def __enter__(self):
        self.scope=ExitStack()
        try:
            life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
            self.scope.enter_context(reserve_native(life, sample))
            if self.notice_preflight is not None:
                self.notice_preflight(sample())
            job=WindowsJob()
            self.scope.callback(job.close)
            return self._start(job)
        except BaseException:
            self.scope.close()
            raise

    def usage_profile_arg(self):
        # Never persist arbitrary user traffic in the shared per-user routing profile.
        return 'off'

    def usage_swaps_arg(self):
        return 64  # pinned q4-lite stock default

    def cap_trial_expert_vram(self):
        return False

    def trial_environment(self):
        return None  # normal launcher inherits its environment; experiments isolate opt-ins

    def engine_executable(self):
        return ENGINE

    def ple_io_arg(self):
        return 'direct'

    def _start(self, job):
        exe=Path(self.engine_executable()).resolve(strict=True); ple=self.ple_io_arg()
        if ple not in ('direct','mmap') or ((exe!=ENGINE or ple!='direct') and not (
                self.tier=='Balanced' and self.stress_budget_mib==4608 and self.ring_slots==256
                and callable(self.notice_preflight) and self.usage_profile_arg()=='off')):
            raise ValueError('Alternative engine/PLE settings require the reserved Balanced comparison.')
        if exe!=ENGINE and not (exe.is_relative_to(DATA/'engine-0.1.76-trial') and exe.name=='strata-q4-lite.exe'):
            raise ValueError('Unexpected trial engine path.')
        swaps=self.usage_swaps_arg()
        if type(swaps) is not int or swaps not in (0,32,64,256) or (swaps in (32,256) and not (
                self.tier=='Balanced' and self.stress_budget_mib in range(2048,4609,256) and self.ring_slots==256
                and callable(self.notice_preflight) and self.usage_profile_arg()=='off')) or (swaps==0 and not (
                self.tier=='Balanced' and self.stress_budget_mib==4608 and self.ring_slots==256
                and callable(self.notice_preflight) and self.usage_profile_arg()=='off')):
            raise ValueError('Static swaps are restricted to the private matched Balanced trial.')
        argv=[str(exe),'--serve','--model',str(self.pack),'--ple-gguf',str(PLE),'--device','0','--max-ctx',str(self.context),'--kv','int8','--chunk',str(self.chunk),'--parallel','1','--vram-reserve','2048','--ram-reserve-mib','3277','--ple-io',ple,'--usage-profile',self.usage_profile_arg()]
        cells = getattr(self, 'private_kv_init_cells', None)
        if cells is not None:
            if not self.private_context_trial or type(cells) is not int or cells not in (8192,16384):
                raise ValueError('KV initialization arms require the private 16K context trial.')
            argv += ['--kv-init-cells', str(cells)]
        if getattr(self,'private_depth_trial',False):
            if cells is not None or swaps!=64 or self.usage_profile_arg()!='off' or self.cap_trial_expert_vram() or ple!='direct' or exe!=ENGINE:
                raise ValueError('Private long depth is stock CUDA with a fixed reduced expert ceiling.')
            argv+=['--vram-budget','8.0']
        if self.cap_trial_expert_vram():
            if self.tier!='Balanced' or self.stress_budget_mib!=4608 or self.ring_slots!=256 or not callable(self.notice_preflight):
                raise ValueError('Fixed card cap is restricted to matched Balanced trials.')
            argv+=['--vram-budget','9.73828125']  # 4,986 * 2 MiB; only reduces the allocation
        if swaps!=64: argv+=['--usage-swaps',str(swaps)]
        if self.stress_budget_mib is not None:
            argv+=['--ram-budget-mib',str(self.stress_budget_mib),'--ring-slots',str(self.ring_slots)]
        elif self.nvme_trial: argv+=['--ram-budget-mib','1536','--ring-slots','256']
        if self.compact_frontier:
            if cells is not None or swaps!=64 or self.usage_profile_arg()!='off' or ple!='direct' or exe!=ENGINE:raise ValueError('Private Compact requires unmodified stock geometry.')
            argv+=['--kv-init-cells',str(self.context),'--vram-budget','6.75']
        if self.vision: argv+=['--vision',str(VISION),'--vision-device','cpu']
        self.log=(self.directory/f'engine-{self.context}-{self.chunk}-{int(self.vision)}.stderr.log').open('wb')
        try:
            self.process=sp.Popen(argv,stdin=sp.PIPE,stdout=sp.PIPE,stderr=self.log,text=True,encoding='utf-8',errors='replace',bufsize=1,cwd=exe.parent,env=self.trial_environment(),creationflags=sp.CREATE_NO_WINDOW | 0x4)  # CREATE_SUSPENDED
            job.assign(self.process)
            resume_windows_process(self.process.pid)
            self.guard=Guard(self.process,self.events,self.stop)
            threading.Thread(target=self.guard.run,daemon=True).start()
            threading.Thread(target=self._read,daemon=True).start()
            end=time.monotonic()+120; info=None
            while True:
                line=self._recv(end)
                if line.startswith('INFO '):info=line
                if line.startswith('READY '):
                    if self.private_context_trial or (self.workspace_trial and self.chunk!=512):
                        # Separate private readiness contract: do not broaden civilian_admission or imply the default deck was qualified at 128/256.
                        pairs=(info or '').split()[1:]; data=dict(s.split('=',1) for s in pairs if '=' in s)
                        expected={'engine':'strata-q4-lite-serve-0','arch':'qwen4exp_q4_lite','backend':'cuda','model':'Qwen4-35B-A3B-Balanced.strata','chunk':str(self.chunk),'images':'0','spec':'off','loop':'0'}
                        if not info or not info.startswith('INFO ') or len(data)!=len(pairs) or line.split()[:2]!=['READY',str(self.context)] or any(data.get(k)!=v for k,v in expected.items()):
                            raise RuntimeError('Native workspace trial did not confirm the requested configuration.')
                    else:
                        require_stock_ready(info, line, tier=self.tier, context=self.context, chunk=self.chunk, vision=self.vision)
                    require_memory(sample())
                    self.info=info; self.ready=line; self.instance_id=uuid.uuid4().hex; return self
        except BaseException:
            self.__exit__(*sys.exc_info());raise
    def _read(self):
        for line in self.process.stdout:self.events.put(line.strip())
        self.events.put('EOF')
    def _recv(self, end):
        while True:
            if self.guard and self.guard.reason: raise RuntimeError(self.guard.reason)
            deadline = min(end, self.stress_deadline) if self.stress_deadline is not None else end
            left=deadline-time.monotonic()
            if left<=0:raise TimeoutError('Strata request deadline')
            try:line=self.events.get(timeout=min(.5,left))
            except Empty:continue
            if line=='EOF' or line.startswith(('ERR ','GUARD ')):raise RuntimeError(f'native engine stopped: {line[:240]}')
            return line
    def __exit__(self, *_):
        try:
            self._shutdown()
        finally:
            self.scope.close()  # Job cleanup precedes releasing the shared host lock.

    def _send(self, command, deadline):
        if self.stress_deadline is None:
            self.process.stdin.write(command)
            self.process.stdin.flush()
            return
        done = Queue(maxsize=1)

        def write():
            try:
                self.process.stdin.write(command)
                self.process.stdin.flush()
            except Exception:
                done.put(False)
            else:
                done.put(True)

        left = deadline - time.monotonic()
        if left <= 0:
            self._stress_write_failed = True
            raise TimeoutError('Strata pipe deadline')
        threading.Thread(target=write, daemon=True).start()
        try:
            if not done.get(timeout=left):
                raise OSError('Strata pipe write failed')
        except (Empty, OSError) as exc:
            self._stress_write_failed = True
            raise TimeoutError('Strata pipe write did not complete') from exc

    def _shutdown(self):
        if self.process is not None:
            if self.process.poll() is None:
                try:
                    if self._stress_write_failed:
                        raise OSError('Refusing to reuse a pipe with an incomplete write.')
                    self._send('STOP\nQUIT\n', time.monotonic()+2)
                    self.process.stdin.close()
                    self.process.wait(timeout=8)
                except (OSError,sp.TimeoutExpired):
                    if self.process.poll() is None:self.process.terminate();self.process.wait(timeout=10)
            self.stop.set()
            if self.process.stdout:self.process.stdout.close()
        if self.log:self.log.close()
    def infer(self, prompt, cap=160, image=None, thinking=False, timeout=160):
        if self.stress_deadline is not None:
            if self.compact_frontier:
                if type(cap) is not int or not 1<=cap<=20000 or type(thinking) is not bool or not 0<timeout<=10800:raise ValueError('Private Compact request outside envelope.')
            elif cap != 256 or image is not None or thinking is not False or not 0 < timeout <= (10800 if getattr(self,'private_depth_trial',False) else 1800 if self.private_context_trial else 180):
                raise ValueError('Stress request does not match the fixed text trial envelope.')
            if time.monotonic() >= self.stress_deadline:
                raise TimeoutError('Native tier deadline expired before request.')
        require_memory(sample())
        ids=self.prompt.ids(prompt,thinking=thinking)
        if len(ids)+cap>self.context-32:raise ValueError('prompt and output budget exceed verified context')
        cmd=f'GEN {cap} temperature=0 seed=13'
        if image:cmd+=' image='+quote(str(image.resolve()),safe='')
        cmd+=' '+','.join(map(str,ids))+'\n'
        begin=time.monotonic()
        end=begin+timeout if self.stress_deadline is None else min(begin+timeout, self.stress_deadline)
        self._send(cmd, end)
        out=[];ttft=None;stat={}
        while True:
            line=self._recv(begin+timeout)
            if line.startswith('T '):
                if ttft is None:ttft=time.monotonic()-begin
                out.append(int(line.split()[1]))
            elif line.startswith('STAT '):
                stat=dict(v.split('=',1) for v in line.split()[1:] if '=' in v)
            elif line.startswith('DONE '):
                fields=line.split();made,actual=int(fields[1]),int(fields[2]);reused=int(fields[8]); prompt_ms,decode_ms=map(float,fields[3:5]);
                return {'prompt_ids':len(ids),'prompt_actual':actual,'completion':made,'reused':reused,'prefill_ms':prompt_ms,'decode_ms':decode_ms,'finish':fields[5],
                        'prefill_tps':float(stat['prefill_tps']) if 'prefill_tps' in stat else None,'decode_tps':float(stat['decode_tps']) if 'decode_tps' in stat else None,
                        'first_token_s':ttft,'wall_s':round(time.monotonic()-begin,4),'text':self.prompt.text(out)}


def append(path,row):
    with path.open('a',encoding='utf-8') as file:file.write(json.dumps(row,ensure_ascii=True)+'\n')

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--maintenance',action='store_true');ap.add_argument('--preflight',action='store_true');a=ap.parse_args()
    if not SYS_SMI:raise RuntimeError('nvidia-smi required')
    for path in (ENGINE,PACK,PLE,VISION,DATA/'tokenizer/tokenizer.json',DATA/'tokenizer/chat_template.jinja'):
        if not path.is_file():raise RuntimeError('missing verified artifact: '+path.name)
    p=Prompt(); sys.path.insert(0,str(REPO/'tests')); import inkling_stress_fixtures as fixtures
    vision=[c for c in fixtures.build_cases() if c['category']=='vision'];assert len(vision)==4
    txt='Reply with exactly ALDER and no other text.';assert len(p.ids(txt))>10 and p.ids(txt)[-4:]!=p.ids(txt,thinking=True)[-4:]
    for case in vision:assert p.ids(case['messages'][0]['content']).count(248056)==1
    initial=sample();print('preflight: stock text + vision tokenization checked;',initial,flush=True)
    if a.preflight:return
    if not a.maintenance:raise RuntimeError('explicit --maintenance required')
    scope=REPO/'artifacts/inkling-matched-36'
    if not all((scope/name).is_file() for name in ('questions.json','answer-key.json')):
        raise RuntimeError('Private matched-36 qualification inputs are not staged. No stop attempted.')
    sys.path.insert(0,str(scope));from grade import parse,same
    questions=parse((scope/'questions.json').read_text(encoding='utf8'))
    key=parse((scope/'answer-key.json').read_text(encoding='utf8'))
    if (not isinstance(questions, list) or not isinstance(key, dict) or len(questions)!=36 or len(key)!=36
            or not all(isinstance(q, dict) and isinstance(q.get('id'), str)
                       and isinstance(q.get('prompt'), str) and q['prompt'].strip() for q in questions)
            or {q['id'] for q in questions} != set(key)):
        raise RuntimeError('Expected exactly 36 matched questions and answers. No stop attempted.')
    run=OUT/time.strftime('run-%Y%m%d-%H%M%SZ',time.gmtime());run.mkdir(exist_ok=False); data=run/'observations.jsonl'
    life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    idle_deadline=time.monotonic()+45
    while True:
        before=life.status(); gg=before.get('gateway_status',{}); flow=gg.get('request_flow',{}); backend=flow.get('backend',{})
        if before.get('owned') and before.get('state')=='running' and not before.get('busy') and gg.get('admission_state')=='open' and flow.get('counters',{}).get('active')==0 and backend.get('state')=='idle' and backend.get('stale') is False:break
        if time.monotonic()>=idle_deadline:raise RuntimeError('Watson not verified idle, no stop attempted')
        time.sleep(2)
    restore=(gg['active_model'],gg['context'],before.get('direct',False)); assert restore[0] and restore[1]>=8192
    append(data,{'kind':'before','model':restore[0],'context':restore[1],'resources':initial})
    stop_attempted=False
    def one(name, e, text, expect=None, cap=160, image=None, thinking=False):
        q=e.infer(text,cap,image,thinking)
        score=None
        if expect is not None:
            try: score=same(parse(q['text']),expect)
            except ValueError:score=False
        append(data,{'kind':'response','id':name,'context':e.context,'chunk':e.chunk,'vision':image is not None,'q':q,'correct':score})
        print(name,'response',score,q['finish'],'prompt/decode',q['prompt_actual'],q['decode_tps'],flush=True)
        if q['finish'] not in ('stop','length'):raise RuntimeError('generation did not finish normally')
        return q
    try:
        stop_attempted=True;st=life.stop()
        if st.get('state')!='stopped':raise RuntimeError('Watson stop not verified; no Strata load')
        append(data,{'kind':'maintenance','action':'Watson stopped'}); print('Watson stopped; isolated native test running.',flush=True)
        for ctx,chunk,pictures in [(8192,256,False),(8192,512,True),(32768,512,False),(100352,512,False)]:
            e=Engine(run,p,ctx,chunk,pictures)
            try:
                with e:
                    append(data,{'kind':'ready','context':ctx,'chunk':chunk,'info':e.info})
                    smoke=one(f'smoke-{ctx}-{chunk}',e,txt,cap=40)
                    if smoke['text']!='ALDER':raise RuntimeError('text smoke did not produce ALDER')
                    if ctx==8192:
                        if not pictures:
                            for q in questions: one(q['id'],e,q['prompt']+'\nReturn your final answer as one JSON value only (number, quoted string or list).',key[q['id']],cap=120)
                        else:
                            for case in vision:
                                content=case['messages'][0]['content']; url=next(b['image_url']['url'] for b in content if b['type']=='image_url'); assert url.startswith('data:image/png;base64,')
                                path=run/(case['id']+'.png');path.write_bytes(base64.b64decode(url.split(',',1)[1],validate=True)); q=one(case['id'],e,content,cap=128,image=path);score,why=fixtures.score(case,q['text'],[]);append(data,{'kind':'vision_score','id':case['id'],'correct':score,'reason':why})
                    # Fresh synthetic text with a target fact at mid-depth and no private data.
                    sizes={8192:(3900,),32768:(15800,30000),100352:(49000,95500)}[ctx]
                    for target in sizes:
                        rng=random.Random(target+chunk); vocabulary=['fox','elm','blue','red','tree','star','river','oak','sand','moon','roof','hill','pen','cloud','brick']
                        filler=' '.join(rng.choices(vocabulary,k=target));cut=len(filler)//2; long=filler[:cut]+'\nThe verification code is LIME-719.\n'+filler[cut:]+ '\nCopy only the verification code, then write 90 lines each containing the word lamp.'
                        q=one(f'perf-{target}-c{chunk}-v{int(pictures)}',e,long,cap=256);append(data,{'kind':'recall','id':f'perf-{target}-c{chunk}-v{int(pictures)}','exact_prefix':q['text'].startswith('LIME-719')})
            except (RuntimeError,TimeoutError,ValueError,OSError) as exc:
                append(data,{'kind':'stopped','context':ctx,'chunk':chunk,'error':str(exc)});print('stopping after gate or runtime failure:',exc,flush=True);break
            finally:
                if e.guard:append(data,{'kind':'resources','context':ctx,'chunk':chunk,'vision':pictures,'samples':e.guard.n,'min_ram_mib':e.guard.minram if e.guard.n else None,'min_vram_mib':e.guard.minvram if e.guard.n else None,'guard':e.guard.reason})
    finally:
        if stop_attempted:
            state=life.status();g=state.get('gateway_status',{})
            if state.get('state')=='stopped':
                life.start(model=restore[0], context=None, direct=restore[2]);state=life.status();g=state.get('gateway_status',{})
            if not(state.get('owned') and state.get('state')=='running' and g.get('active_model')==restore[0] and g.get('context')==restore[1]):
                append(data,{'kind':'restore','verified':False,'state':state.get('state')});raise RuntimeError('Watson restore not verified; inspect immediately')
            append(data,{'kind':'restore','model':restore[0],'context':restore[1],'verified':True});print('Watson restored and verified',restore[:2],flush=True)

if __name__=='__main__':main()

"""One guarded Compact CPU-vision depth rung; no shared-stack maintenance."""

import argparse
from datetime import datetime, timezone
import inspect
import json
import math
import os
from pathlib import Path
import re
import struct
import time
import zlib

import balanced_console as bc
from balanced_warm_trial import CASES, VerbatimPrompt, sha, slab_geometry
from bench import Engine, VISION
from compare_notice_budget import _BACKOFF, append_event, bounded_read
from compare_stock_tiers import PINS
from local_stack.civilian_admission import COMPACT_START, require_memory, require_stock_ready

RUNGS = {100000:120832,125000:145408,150000:170496,175000:195584}
CAP, MARGIN, TIMEOUT = 20000, 32, 10800
RECEIPT = 'retry-20261206-001203Z'
EVENTS_SHA = '16ebb959deb6fd84a8eab85704f64a7540031370735d8d035ae6d40e87ec8e89'
LOG_SHA = '0b2ab0b2a6b290eeb1a479c95f826cd34549dde977fc516c671ccd52faa50078'
VISION_SHA = '950cf1924f70cc7022d77a8608e2530441c877c4668095571392ded39f2005b0'
NOTICE = next(expected for name,_,expected in CASES if name=='notice')
_GEOMETRY = ((720896,6560),(868352,2576),(1392640,784),(1654784,320))
_NO_SSD = b'drive reads of experts: 0 (every expert was in VRAM or pinned RAM)'
_SSD = re.compile(rb'SSD tier: [0-9]+ layer calls, [0-9]+ ring hits, ([0-9]+) reads')
_CPU_IMAGE = re.compile(rb'^\[vision\] 1 picture\(s\), (\d+) picture rows, encoded in [\d.]+ s \(cpu, CPU for at least one\)',re.M)


def historical(folder):
    events=bounded_read(folder/'events.jsonl'); log=bounded_read(folder/'cpu-vision/engine-100352-512-1.stderr.log')
    if sha(events)!=EVENTS_SHA or sha(log)!=LOG_SHA or _NO_SSD not in log:
        raise ValueError('Historical Compact CPU vision receipts not verified.')
    rows=[json.loads(line) for line in events.splitlines()]
    ready,=[r for r in rows if r.get('kind')=='ready' and r.get('vision') is True]
    end,=[r for r in rows if r.get('kind')=='resource' and r.get('vision') is True]
    if end['trip'] is not None or not _CPU_IMAGE.search(log):
        raise ValueError('Historical guard or CPU projection not verified.')
    return ready['before'],end


def startup_requirements(prior, end, context, *, managed_host=None):
    # Debit estimated KV growth and the full expert displacement implied by the
    # experiment. Do not credit possible GPU savings in the RAM calculation.
    growth=math.ceil(1.02*1024*(context/100352-1))
    displacement=(4095-3456)*2
    ram_cost=prior['ram_mib']-end['min_ram']+displacement+256
    vram_floor=end['min_vram']+displacement-growth
    inherited_floor=prior['ram_mib']+displacement+256
    reserve_floor=1536+ram_cost
    qualified_floor=None
    if managed_host is not None:
        from managed_compact_ram import cold_floor
        qualified_floor=cold_floor(context,managed_host)
    effective=qualified_floor if qualified_floor is not None else inherited_floor
    return dict(minimum_ram_mib=max(COMPACT_START[0],reserve_floor,effective),
                 ram_policy_basis='matched_cold_trials_plus_128_mib' if qualified_floor is not None else 'legacy_projection',
                 old_start_ram_mib=prior['ram_mib'],old_min_ram_mib=end['min_ram'],
                 modelled_pinned_ram_displacement_mib=displacement,padding_ram_mib=256,
                 inherited_ram_floor_mib=inherited_floor,modelled_reserve_ram_floor_mib=reserve_floor,
                minimum_vram_mib=max(COMPACT_START[1],prior['vram_mib']),
                modelled_ram_cost_mib=ram_cost, modelled_vram_floor_mib=vram_floor, kv_growth_estimate_mib=growth)


def startup_gate(observed, prior, end, context, *, managed_host=None):
    require_memory(observed,startup=True)
    policy=startup_requirements(prior,end,context,managed_host=managed_host)
    ram=observed['ram_mib']-(prior['ram_mib']-end['min_ram'])-(4095-3456)*2-256
    vram=policy['modelled_vram_floor_mib']+min(0,observed['vram_mib']-prior['vram_mib'])
    if (ram<1536 or vram<896 or observed['ram_mib'] < policy['minimum_ram_mib']
            or observed['vram_mib'] < prior['vram_mib']):
        raise RuntimeError('Insufficient conservative Compact startup headroom.')
    return dict(modelled_ram_floor_mib=ram,modelled_vram_floor_mib=vram,kv_growth_estimate_mib=policy['kv_growth_estimate_mib'])


# Experiment only: the production owner still uses startup_gate unmodified.
RAM_TRIAL_WINDOW_MIB = (7200, 7350)


def lower_ram_trial_gate(observed, prior, end, context):
    require_memory(observed,startup=True)
    if context != RUNGS[175000]:
        raise ValueError('The startup RAM trial is specific to the 195,584-token Compact build.')
    policy = startup_requirements(prior,end,context)
    lo, hi = RAM_TRIAL_WINDOW_MIB
    ram, vram = observed['ram_mib'], observed['vram_mib']
    reserve = ram-policy['modelled_ram_cost_mib']
    if (not lo <= ram <= hi or vram < policy['minimum_vram_mib']
            or reserve < 1536 or policy['modelled_vram_floor_mib'] < 896):
        raise RuntimeError(f'Lower-RAM trial refused: observed {ram:.1f} MiB RAM / {vram:.0f} MiB VRAM; '
                           f'need RAM within {lo}–{hi} MiB, VRAM at least {policy["minimum_vram_mib"]:.0f} MiB and unchanged reserves.')
    return dict(observed_ram_mib=ram,observed_vram_mib=vram,modelled_ram_floor_mib=reserve,
                modelled_vram_floor_mib=policy['modelled_vram_floor_mib'],kv_growth_estimate_mib=policy['kv_growth_estimate_mib'])


class FrontierEngine(Engine):
    def trial_environment(self):
        return {k:v for k,v in os.environ.items() if not k.upper().startswith('STRATA_')}


def native_ready(worker, raw):
    context=worker.context
    require_stock_ready(worker.info,worker.ready,tier='Compact',context=context,chunk=512,vision=True)
    argv=worker.process.args
    flags={'--kv':'int8','--kv-init-cells':str(context),'--max-ctx':str(context),'--chunk':'512',
           '--parallel':'1','--vram-budget':'6.75','--vram-reserve':'2048','--ram-reserve-mib':'3277',
           '--vision':str(VISION),'--vision-device':'cpu','--usage-profile':'off','--ple-io':'direct'}
    if (Path(argv[0])!=bc.ENGINE or set(argv)&{'--ram-budget-mib','--ring-slots'} or any(
            argv.count(k)!=1 or argv.index(k)+1>=len(argv) or argv[argv.index(k)+1]!=v for k,v in flags.items())):
        raise ValueError('Native launch does not match the fixed Compact frontier.')
    kv=re.findall(rb'^kv: (\d+\.\d+) of (\d+\.\d+) GiB mapped',raw,re.M)
    chunks=re.findall(rb'^tier: (\d+) of (\d+) chunks of experts on the card',raw,re.M)
    rows=slab_geometry(raw)
    gpu=bc.gpu_count({'info':worker.info})
    host=re.findall(r'(?:^| )host_experts=(\d+)(?= |$)',worker.info)
    if (len(kv)!=1 or kv[0][0]!=kv[0][1] or abs(float(kv[0][0])-1.02*context/100352)>0.04 or len(chunks)!=1
            or not 1<=int(chunks[0][0])<=3456 or int(chunks[0][1])!=4095 or _BACKOFF.search(raw)
            or [(s,n) for s,_,n in rows]!=list(_GEOMETRY) or sum(g for _,g,_ in rows)!=gpu
            or len(host)!=1 or gpu+int(host[0])!=10240 or any(int(v) for v in _SSD.findall(raw))):
        raise ValueError('Full rounded KV mapping or pinned-only Compact placement unverified.')
    return dict(kv_native_rounded_gib=float(kv[0][0]),card_chunks=int(chunks[0][0]),
                vram_experts=gpu,pinned_experts=int(host[0]),ssd_experts=0)


def color_png(rgb):
    def chunk(tag, data):
        return struct.pack('>I',len(data))+tag+data+struct.pack('>I',zlib.crc32(tag+data))
    wh=128
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',wh,wh,8,2,0,0,0))+
            chunk(b'IDAT',zlib.compress((b'\0'+bytes(rgb)*wh)*wh))+chunk(b'IEND',b''))


def parts(text):
    return [{'type':'image'},{'type':'text','text':text}]


def long_prompt(prompt,target,expansion,*,pressure=False):
    """Fit pre-expansion IDs from a measured same-size image delta, not a guess."""
    seal='SEAL-'+sha(f'compact-frontier/{target}'.encode())[:10].upper()
    if pressure:
        suffix=('\n\nProduce a very long Markdown handbook in exactly 1650 numbered entries about accessible '
                'and maintainable web interfaces. Each entry must be at least one full sentence and uniquely '
                'numbered on its own line. Begin at 1, continue without summarizing or abbreviating, do not stop '
                'before 1650. Write only the entries.')
    else:
        suffix=('\n\nRead the seal and identify the solid image color (RED or BLUE). Return the seal on line 1 '
                'and color on line 2. Then leave a blank line and copy this notice verbatim:\n\n'+NOTICE)
    def build(n):
        return parts('Inventory:'+' pebble'*(n//2)+'\nArchive seal: '+seal+'\n'+' pebble'*(n-n//2)+suffix)
    def count(n): return len(prompt.ids(build(n),thinking=False))
    goal=target-expansion
    base=count(0)
    scale=(count(512)-base)/512
    if not 0.5<=scale<=4:
        raise ValueError('Unexpected filler tokenization slope.')
    estimate=round((goal-base)/scale)
    low,high=max(0,estimate-16),min(200000,estimate+16)
    if not low<=high or count(low)>goal or count(high)<goal:
        low,high=0,200000
    while low<=high:
        mid=(low+high)//2; n=count(mid)
        if n==goal: return build(mid),seal,n
        if n<goal: low=mid+1
        else: high=mid-1
    # BPE boundary can skip a count; vary bounded neutral prefix tokens.
    for n in range(max(0,high-3),low+1):
        content=build(n)
        for extra in range(1,8):
            adjusted=parts('Log '*extra+content[1]['text'])
            if len(prompt.ids(adjusted,thinking=False))==goal: return adjusted,seal,goal
    raise ValueError('Cannot fit the exact mixed native target with this tokenizer.')


def quality_suite(engine, directory, emit, *, target, deadline, sampler=bc.sample, pressure=False):
    """Pixel/depth grade plus an optional distinct uncached decode-pressure holdout."""
    paths={}
    for name,rgb in (('RED',(255,0,0)),('BLUE',(0,0,255))):
        raw=color_png(rgb); path=directory/(name.lower()+'.png')
        with path.open('xb') as f: f.write(raw)
        paths[name]=(path,sha(raw))
    process,guard=engine.process,engine.guard
    def check():
        require_memory(sampler())
        if engine.process is not process or engine.guard is not guard or process.poll() is not None:
            raise RuntimeError('Compact owner changed.')
        n,ram,vram,fault=guard.summary()
        if fault or not n or not (math.isfinite(ram) and math.isfinite(vram)) or ram<1536 or vram<896:
            raise RuntimeError('Compact watchdog or memory reserve not verified.')
    def ask(label,content,color,expected,cap,native_target=None):
        path,digest=paths[color]; template=len(engine.prompt.ids(content,thinking=False))
        projected=template+(expansion if native_target is not None else 0)
        if projected+cap+MARGIN>engine.context or sha(path.read_bytes())!=digest:
            raise RuntimeError('Image bytes or request envelope changed.')
        emit('request_begin',case=label,template_input=template,projected_input=projected,requested_cap=cap)
        check(); left=deadline-time.monotonic()
        if left<=0: raise TimeoutError('Compact rung deadline expired.')
        result=engine.infer(content,image=path,cap=cap,thinking=False,timeout=min(TIMEOUT,left))
        check()
        actual,out,reused=(result[k] for k in ('prompt_actual','completion','reused'))
        if (result['prompt_ids']!=template or any(type(v) is not int for v in (actual,out,reused))
                or not template<actual<=engine.context-cap-MARGIN or not 0<=out<=cap or reused!=0
                or sha(path.read_bytes())!=digest or result['finish'] not in ('stop','length')):
            raise RuntimeError('Native mixed token accounting or image identity unverified.')
        verbatim=expected is not None and result['text']==expected and result['finish']=='stop'
        correct=(actual==native_target and actual-template==expansion and out==cap and result['finish']=='length'
                 and bool(result['text'].strip()) if expected is None
                 else result['text'].strip()==expected and result['finish']=='stop')
        row=dict(case=label,template_input=template,actual_input=actual,reused_input=reused,
                 image_expansion=actual-template,image_sha256=digest,requested_cap=cap,actual_output=out,
                 finish=result['finish'],correct=correct,byte_exact=verbatim,expected_sha256=sha(expected.encode()) if expected is not None else None,
                 answer_sha256=sha(result['text'].encode()),target_input=native_target,
                 target_met=native_target is None or actual==native_target)
        row.update({key:result[key] for key in ('prefill_ms','decode_ms','prefill_tps','decode_tps','first_token_s','wall_s')})
        emit('request',**row)
        return row
    content=parts('What is the solid color in this image? Answer with exactly RED or BLUE.')
    red=ask('pixel-red',content,'RED','RED',128)
    blue=ask('pixel-blue',content,'BLUE','BLUE',128)
    expansion=red['image_expansion']
    if not red['correct'] or not blue['correct'] or expansion!=blue['image_expansion']:
        emit('pixel_gate',verified=False)
        return dict(pixels_verified=False,qualified=False)
    emit('pixel_gate',verified=True,image_expansion=expansion)
    content,seal,_=long_prompt(engine.prompt,target,expansion)
    long=ask('depth-image',content,'BLUE',seal+'\nBLUE\n\n'+NOTICE,CAP,target)
    result=dict(pixels_verified=True,qualified=long['correct'] and long['target_met'] and long['actual_output']>100,
                cap_exhaustion_tested=False,depth=long)
    if pressure and result['qualified']:
        content,_,_=long_prompt(engine.prompt,target,expansion,pressure=True)
        decode=ask('decode-pressure',content,'RED',None,CAP,target)
        result.update(decode_pressure=decode,cap_exhaustion_tested=decode['correct'])
    return result


def run(target, *, lower_ram=False, shape_headroom=False, direct_sampler=False):
    if direct_sampler:
        if not lower_ram or target != 175000:
            raise ValueError('Direct qualification sampler is not a production option.')
        import bench
        from compact_ram_nvml import qualification_sampler
        with qualification_sampler(bench,bc,bc.HOST) as pin:
            return _run(target,lower_ram=lower_ram,shape_headroom=shape_headroom,sampler_pin=pin)
    return _run(target,lower_ram=lower_ram,shape_headroom=shape_headroom)


def _run(target, *, lower_ram=False, shape_headroom=False, sampler_pin=None):
    if shape_headroom and not lower_ram:
        raise ValueError('RAM shaping is restricted to the isolated lower-RAM trial.')
    if lower_ram and target!=175000:
        raise ValueError('The lower-RAM trial only admits the exact 175,000-input rung.')
    gate=lower_ram_trial_gate if lower_ram else startup_gate
    context=RUNGS[target]
    if 'compact_frontier' not in inspect.signature(Engine.__init__).parameters:
        raise RuntimeError('Compact-only native hook unavailable.')
    root=bc.OUT/RECEIPT; prior,end=historical(root)
    life=bc.StackLifecycle(registry_path=bc.HOST/'config/models.json',state_dir=bc.HOST/'.runtime/local-stack',runtime_root=bc.HOST)
    bc.require_stopped(life.status())
    first=bc.sample()
    ballast=None
    if shape_headroom:
        require_memory(first,startup=True)
        floor=startup_requirements(prior,end,context)['minimum_vram_mib']
        if first['vram_mib']<floor or not RAM_TRIAL_WINDOW_MIB[0]<=first['ram_mib']<=RAM_TRIAL_WINDOW_MIB[1]+2048:
            raise RuntimeError(f'Cold host cannot reach the experimental band within its shaping budget: '
                               f'{first["ram_mib"]:.1f} MiB RAM / {first["vram_mib"]} MiB VRAM.')
        from compact_ram_ballast import Ballast
        ballast=Ballast(bc.sample,min_vram_mib=floor)
    else:
        gate(first,prior,end,context)
    paths=bc.paths(); paths.pop('Balanced'); paths.update(Compact=bc.DATA/'Qwen4-35B-A3B-Compact.strata',vision=VISION,
        driver=Path(__file__).resolve(),bench=bc.OUT/'bench.py',history=root/'events.jsonl',
        history_native=root/'cpu-vision/engine-100352-512-1.stderr.log')
    if sampler_pin is not None:
        from compact_ram_nvml import REL
        paths.update(direct_sampler=Path(__file__).with_name('compact_ram_nvml.py'), direct_sampler_native=bc.HOST/REL)
    host=bc.host_facts(); files=bc.ArtifactSnapshot(paths); hashes=files.hashes()
    pins={k:PINS[k] for k in ('Compact','engine','ple','template','tokenizer')}
    pins.update(vision=VISION_SHA,history=EVENTS_SHA,history_native=LOG_SHA)
    if sampler_pin is not None:
        pins['direct_sampler_native']=sampler_pin
    if any(hashes.get(k)!=v for k,v in pins.items()): raise ValueError('Compact frontier pins did not verify.')
    run_prefix='compact-ram-trial-' if lower_ram else 'compact-frontier-'
    out=bc.OUT/datetime.now(timezone.utc).strftime(run_prefix+'%Y%m%d-%H%M%SZ'); out.mkdir()
    with (out/'events.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        def emit(stage,**fields): append_event(journal,stage=stage,**fields)
        def stable():
            files.check()
            if bc.host_facts()!=host: raise RuntimeError('Host identity changed.')
        def ballast_receipt(stage):
            if ballast is None:
                return
            evidence=ballast.verify()
            emit(stage,**evidence)
            if evidence['allocated_mib'] and evidence['verified'] is not True:
                raise RuntimeError('Experiment ballast residency could not be verified.')
        def reserved(observed):
            # Engine invokes this only while the shared supervisor lock is held.
            if ballast is not None:
                engine.scope.callback(ballast.close)
                emit('before_shape',observed_ram_mib=observed['ram_mib'],observed_vram_mib=observed['vram_mib'])
                observed=ballast.shape()
                ballast_receipt('ballast_before_launch')
            gate(observed,prior,end,context); stable()
            emit('reserved',**gate(bc.sample(),prior,end,context))
        emit('plan',context=context,target_input=target,requested_cap=CAP,host=host,sha256=hashes,
             **({'trial_only':True,'ram_trial_window_mib':RAM_TRIAL_WINDOW_MIB,'shape_headroom':shape_headroom} if lower_ram else {}))
        log=out/f'engine-{context}-512-1.stderr.log'; start=time.monotonic(); deadline=start+TIMEOUT
        try:
            engine=FrontierEngine(out,VerbatimPrompt(),context,512,True,tier='Compact',compact_frontier=True,
                                  notice_preflight=reserved,stress_deadline=deadline)
            with engine as worker:
                stable(); emit('ready',ready_s=time.monotonic()-start,**native_ready(worker,bounded_read(log)))
                ballast_receipt('ballast_ready')
                if lower_ram:
                    samples, ram, vram, fault=worker.guard.summary()
                    if fault or not samples or ram<1536 or vram<896:
                        raise RuntimeError('Unverified startup-only samples.')
                    emit('startup_sampled_low',guard_samples=samples,min_ram_mib=ram,min_vram_mib=vram)
                try:
                    result=quality_suite(worker,out,emit,target=target,deadline=deadline,sampler=bc.sample,pressure=lower_ram)
                except (RuntimeError, ValueError, OSError) as exc:
                    if lower_ram:
                        count, ram, vram, fault=worker.guard.summary()
                        text=str(exc)
                        if fault:
                            code='physical_reserve' if fault.startswith('Free RAM/VRAM ') else 'telemetry_fault'
                        elif text.startswith('Stale physical memory sample'):
                            code='stale_telemetry'
                        elif text.startswith('native engine stopped'):
                            code='native_inference_stopped'
                        elif isinstance(exc, TimeoutError):
                            code='deadline'
                        else:
                            code='request_or_accounting_unverified'
                        emit('workload_failure',code=code,guard_samples=count,min_ram_mib=ram,min_vram_mib=vram)
                    raise
                ballast_receipt('ballast_after_workload')
            if worker.process.poll()!=0: raise RuntimeError('Owned Compact process did not close cleanly.')
            bc.require_stopped(life.status()); require_memory(bc.sample()); stable()
            raw=bounded_read(log); n,ram,vram,fault=worker.guard.summary()
            cpu_rows=[int(x) for x in _CPU_IMAGE.findall(raw)]
            expected_rows=(3 if result['pixels_verified'] else 2)+int('decode_pressure' in result)
            if (fault or not n or not math.isfinite(ram) or not math.isfinite(vram) or ram<1536 or vram<896
                    or _NO_SSD not in raw or any(int(x) for x in _SSD.findall(raw)) or _BACKOFF.search(raw)
                    or len(cpu_rows)!=expected_rows):
                raise RuntimeError('Final CPU image, guard, or zero expert SSD proof missing.')
            if lower_ram:
                result['lower_ram_passed']=result['qualified'] and result.get('cap_exhaustion_tested') is True
            emit('closed',cpu_image_rows=cpu_rows,guard_samples=n,min_ram_mib=ram,min_vram_mib=vram,
                 stderr_sha256=sha(raw),**result)
        except BaseException as exc:
            emit('refused',error_type=type(exc).__name__); raise
    return result


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--confirmed-compact-frontier',action='store_true',required=True)
    cli.add_argument('--target',type=int,choices=RUNGS,required=True)
    cli.add_argument('--trial-lower-ram',action='store_true',help='Isolated 175K experiment only; never configures the serving owner.')
    cli.add_argument('--shape-trial-headroom',action='store_true',help='Opt-in bounded process-local RAM ballast for the isolated trial only.')
    args=cli.parse_args()
    result=run(args.target,lower_ram=args.trial_lower_ram,shape_headroom=args.shape_trial_headroom)
    print(result,flush=True)
    if args.trial_lower_ram and result.get('lower_ram_passed') is not True:
        raise SystemExit(1)


if __name__=='__main__': main()

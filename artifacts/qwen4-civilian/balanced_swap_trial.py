"""Private stock Balanced A/B/A: normal swaps, zero swaps, normal swaps."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import time

from bench import Engine
from balanced_warm_trial import (BUDGET, CASES, SLOTS, TARGET_TPS, TIER, BalancedEngine,
    VerbatimPrompt, bind_capacity, infer, placement, profile_attestation, rate_bounds, sha,
    slab_geometry, startup_chunks)
from compare_notice_budget import append_event, bounded_read, number
from compare_ring_at_boundary import CONDITIONS, load_source, project_start, verify_pins
from compare_stock_tiers import (ArtifactSnapshot, DATA, ENGINE, HOST, OUT, PLE, StackLifecycle,
    final_ssd_report, host_facts, require_memory, require_stopped, sample)
from local_stack.civilian_tier_trial import _reduce

ORDER = (('normal-pre',64), ('static',0), ('normal-post',64))
TASKS = CASES + (('arithmetic', 'A school packs 17 trays with 19 pencils each, then donates 76 pencils. '
                 'How many pencils remain? Reply with only the integer.', '247'),)
_TRACKING = re.compile(rb'^usage tracking: (\d{1,12}) rounds, (\d{1,12}) swaps,',re.MULTILINE)


class StaticEngine(BalancedEngine):
    def usage_swaps_arg(self):
        return 0


def tracker(log, swaps):
    matches = _TRACKING.findall(log)
    if swaps==0 and b'usage tracking:' not in log and b'usage tracking could not allocate' not in log:
        return dict(rounds=None,swaps=None,tracking_report_present=False)
    if swaps==64 and len(matches)==1 and b'usage tracking could not allocate' not in log:
        rounds,actual = map(int,matches[0])
        if rounds>0 and 0<actual<=64*rounds:
            return dict(rounds=rounds,swaps=actual,tracking_report_present=True)
    raise ValueError('Native tracking diagnostics conflict with the requested arm or do not prove active swaps.')


def ids():
    return [(name,sha(prompt.encode()),sha(expected.encode())) for name,prompt,expected in TASKS]


def compare(results):
    if list(results) != [arm for arm,_ in ORDER]:
        raise ValueError('Require a complete serial A/B/A.')
    if any([r['case'] for r in rows] != [t[0] for t in TASKS] for rows in results.values()):
        raise ValueError('Missing fixed workload rows.')
    comparisons = []
    for i,(case,prompt_hash,expected_hash) in enumerate(ids()):
        a,b,c = (rows[i] for rows in results.values())
        group = (a,b,c)
        exact = all(r['correct'] is True and r['answer_sha256']==r['expected_sha256']==expected_hash
                    and r['prompt_sha256']==prompt_hash and r['finish']=='stop' and r['reused_input']==0
                    and 0<r['fresh_input']==r['actual_input']==r['template_input'] and r['actual_output']>0 for r in group)
        matched = exact and all(len({r[k] for r in group})==1 for k in ('fresh_input','actual_output'))
        low, middle, high = (rate_bounds(r) for r in group) if case!='arithmetic' else (None,None,None)
        verified = bool(matched and low and middle and high and middle[0]>=TARGET_TPS and middle[0]>max(low[1],high[1]))
        comparisons.append(dict(case=case,exact=[r['correct'] for r in group],matched=matched,
                                decode_tps=[r['decode_tps'] for r in group],static_target_verified=verified))
    return dict(order=ORDER,comparisons=comparisons,target_decode_tps=TARGET_TPS,
                candidate=all(r['static_target_verified'] for r in comparisons[:2]) and comparisons[2]['matched'],
                independently_validate=True,promoted=False)


def run_trial(out,source,*,prompt,life,files,host):
    seen={source['instance_id']}; last_close=source['closed_at']; results={}
    with (out/'swaps.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        for arm,swaps in ORDER:
            folder=out/arm; folder.mkdir()
            logpath=folder/'engine-8192-512-0.stderr.log'
            rows=[]; admitted=False

            def preflight(observed):
                nonlocal admitted
                projected=project_start(source,observed)
                if observed['at']<last_close:
                    raise RuntimeError('Reservation sample predates previous closure.')
                files.check()
                if host_facts()!=host:
                    raise RuntimeError('Host identity changed under reservation.')
                append_event(journal,stage='admitted',arm=arm,usage_swaps=swaps,start=observed,**projected)
                admitted=True
            try:
                require_stopped(life.status()); project_start(source,sample())
                start=time.monotonic()
                cls=StaticEngine if swaps==0 else BalancedEngine
                engine=cls(folder,prompt,profile=None,preflight=preflight)
                if engine.usage_swaps_arg()!=swaps or engine.usage_profile_arg()!='off':
                    raise RuntimeError('Native argument contract changed.')
                with engine as worker:
                    if not admitted or worker.instance_id in seen:
                        raise RuntimeError('Unbound admission or reused native instance.')
                    seen.add(worker.instance_id)
                    initial=bounded_read(logpath)
                    counts=placement(initial,worker.info)
                    capacity=bind_capacity(initial,counts,source,'stock')
                    profile_attestation(initial,'stock',None)
                    append_event(journal,stage='ready',arm=arm,instance=worker.instance_id,profile='off',
                                 readiness_s=time.monotonic()-start,**counts,**capacity)
                    for name,text,expected in TASKS:
                        result,before,after=infer(worker,text)
                        row=dict(_reduce(name,text,expected,result,8192,before,after),
                                 template_input=result['prompt_ids'],finish=result['finish'])
                        rows.append(row)
                        append_event(journal,stage='case',arm=arm,observation=row)
                if worker.process.poll()!=0:
                    raise RuntimeError('Native process did not close cleanly.')
                require_stopped(life.status()); require_memory(sample()); files.check()
                if host_facts()!=host:
                    raise RuntimeError('Host identity changed during execution.')
                n,ram,vram,fault=worker.guard.summary()
                if fault or not number(n,integer=True,minimum=1) or not number(ram,minimum=1792) or not number(vram,minimum=1024):
                    raise RuntimeError('Guard evidence or measured memory cushion failed.')
                log=bounded_read(logpath)
                profile_attestation(log,'stock',None)
                if placement(log,worker.info)!=counts or (ssd:=final_ssd_report(logpath)) is None:
                    raise RuntimeError('Final placement/SSD evidence absent.')
                if any((folder/f).exists() for f in ('routing.usage','routing.usage.tmp')):
                    raise RuntimeError('Unexpected trial-local persisted profile.')
                usage=tracker(log,swaps)
                last_close=time.time()
                append_event(journal,stage='closed',arm=arm,closed_at=last_close,guard_samples=n,min_ram_mib=ram,
                             min_vram_mib=vram,final_ssd=ssd,tracking=usage,stderr_sha256=sha(log))
                results[arm]=rows
            except BaseException as exc:
                append_event(journal,stage='stopped',arm=arm,error_type=type(exc).__name__)
                raise
        result=compare(results)
        append_event(journal,stage='verdict',**result)
        return result


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--confirmed-balanced-swaps',action='store_true',required=True)
    cli.add_argument('--source-dir',type=Path,required=True)
    args=cli.parse_args()
    if not callable(getattr(Engine,'usage_swaps_arg',None)):
        cli.error('The pinned runner lacks the scoped swap override hook.')
    folder=args.source_dir.resolve(strict=True)
    if folder.parent!=OUT.resolve():
        cli.error('Choose one ladder receipt directly below the benchmark directory.')
    source,conditions,digests=load_source(folder,TIER,BUDGET)
    log=bounded_read(folder/'balanced-4608'/TIER/'engine-8192-512-0.stderr.log')
    if sha(log)!=source['source_sha256']['stderr']:
        raise ValueError('Source placement evidence no longer matches the receipt.')
    source=dict(source,chunks=startup_chunks(log),slabs=slab_geometry(log))
    life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    require_stopped(life.status()); project_start(source,sample())
    host=host_facts(); root=Path(__file__).resolve().parents[2]
    paths={TIER: DATA/'Qwen4-35B-A3B-Balanced.strata','engine':ENGINE,'ple':PLE,
           'tokenizer':DATA/'tokenizer/tokenizer.json','template':DATA/'tokenizer/chat_template.jinja',
           'build':ENGINE.parent/'BUILD.json','workload':root/'local_stack/civilian_tier_trial.py',
           'admission':root/'local_stack/civilian_admission.py','bench':OUT/'bench.py',
           'driver':Path(__file__).resolve(),'warm_helper':OUT/'balanced_warm_trial.py',
           'ring_helper':OUT/'compare_ring_at_boundary.py','source_helper':OUT/'compare_notice_budget.py'}
    paths.update({p.name:p for p in ENGINE.parent.glob('*.dll')})
    if any(not p.is_absolute() for p in paths.values()):
        raise ValueError('Every artifact pin must be absolute.')
    files=ArtifactSnapshot(paths); hashes=files.hashes(); verify_pins(conditions,hashes,host,TIER)
    out=OUT/datetime.now(timezone.utc).strftime('balanced-swaps-%Y%m%d-%H%M%SZ'); out.mkdir()
    with (out/'conditions.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        append_event(journal,source=folder.name,source_hashes=digests,source_native=source['source_sha256'],host=host,
                     sha256=hashes,conditions=dict(CONDITIONS,budget_mib=BUDGET,ssd_ring_slots=SLOTS,usage_profile='off',
                     workload='balanced-static-swap-v1'),order=ORDER,fixtures=ids())
    print(run_trial(out,source,prompt=VerbatimPrompt(),life=life,files=files,host=host),flush=True)


if __name__=='__main__':
    main()

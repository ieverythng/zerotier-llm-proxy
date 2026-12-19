"""One stock Balanced 512/alternate/512 workspace cohort; operator-run only."""

import argparse
from datetime import datetime, timezone
import inspect
import os
from pathlib import Path
import time

from bench import Engine
from balanced_30_trial import COMPOSITION, TRANSFORM
from balanced_warm_trial import (CASES, TIER, VerbatimPrompt, infer, profile_attestation,
                                 rate_bounds, sha, slab_geometry, startup_chunks)
from compare_notice_budget import _BACKOFF, _PLACEMENT, append_event, bounded_read, number
from compare_ring_at_boundary import CONDITIONS, gpu_count, load_source, project_start, verify_pins
from compare_stock_tiers import (ArtifactSnapshot, DATA, ENGINE, HOST, OUT, PLE, StackLifecycle,
    final_ssd_report, host_facts, require_memory, require_stopped, sample)
from local_stack.civilian_tier_trial import _reduce

BUDGETS = range(2048, 4609, 256)
_PREFIX = '\n'.join(f'Record {i:03}: shelf {i%13:02}, {11+i%17} folded brochures; inspected at noon; no labels missing.'
                    for i in range(1,81))
PREFIX = ('long-prefix', _PREFIX+'\nRecord 081: sealed envelope; suffix code RAVEN-614.\n\n'
          'What is the suffix code in the last record? Reply only with the exact code.', 'RAVEN-614')
TASKS = CASES + (TRANSFORM, PREFIX)


class WorkspaceEngine(Engine):
    def trial_environment(self):
        return {key:value for key,value in os.environ.items() if not key.upper().startswith('STRATA_')}


def placement(log, info, budget, source_slabs):
    hits = _PLACEMENT.findall(log)
    if len(hits)!=1 or _BACKOFF.search(log):
        raise ValueError('Missing unique native placement or pin backoff detected.')
    disk,actual_budget,slots = map(int,hits[0]); gpu=gpu_count({'info':info})
    geometry=slab_geometry(log); chunks,total=startup_chunks(log)
    if ((actual_budget,slots)!=(budget,256) or not 0<disk<=10240-gpu
            or [(s,n) for s,_,n in geometry]!=[(s,n) for s,_,n in source_slabs]
            or sum(g for _,g,_ in geometry)!=gpu):
        raise ValueError('Native stock geometry, slot count, or budget does not match.')
    return dict(ssd_experts=disk,vram_experts=gpu,ram_experts=10240-gpu-disk,
                card_chunks=chunks,total_expert_chunks=total,slab_classes=geometry)


def launch_evidence(worker, chunk, budget):
    argv=worker.process.args
    expected={'--chunk':str(chunk),'--max-ctx':'8192','--parallel':'1','--ring-slots':'256',
              '--ram-budget-mib':str(budget),'--vram-reserve':'2048','--ram-reserve-mib':'3277',
              '--ple-io':'direct','--kv':'int8','--usage-profile':'off','--model':str(worker.pack), '--ple-gguf':str(PLE)}
    info=worker.info.split()
    if (not argv or Path(argv[0])!=ENGINE or any(argv.count(k)!=1 or argv.index(k)+1>=len(argv) or
            argv[argv.index(k)+1]!=v for k,v in expected.items()) or
            [entry for entry in info if entry.startswith('chunk=')]!=[f'chunk={chunk}'] or
            set(argv)&{'--vram-budget','--usage-swaps','--vision'}):
        raise ValueError('Actual native chunk or untouched stock settings are unverified.')
    return list(argv)


def compare(cohort):
    if len(cohort)!=3: raise ValueError('A closed cohort requires exactly three instances.')
    outcomes=[]
    for i,(name, prompt, answer) in enumerate(TASKS):
        rows=[arm['cases'][i] for arm in cohort]
        matched=all(r['case']==name and r['prompt_sha256']==sha(prompt.encode()) and
                    r['answer_sha256']==r['expected_sha256']==sha(answer.encode()) and r['correct'] is True and
                    r['finish']=='stop' and r['reused_input']==0 and
                    r['actual_input']==r['fresh_input']==r['template_input'] and r['actual_output']>0 for r in rows)
        matched=matched and all(len({r[k] for r in rows})==1 for k in ('fresh_input','actual_output'))
        bounds=[rate_bounds(r) for r in rows] if name!='long-prefix' else [None]*3
        outcomes.append(dict(case=name,matched_exact_fresh=matched,correct=[r['correct'] for r in rows],
                             template_input=[r['template_input'] for r in rows],
                             prefill_tps=[r['prefill_tps'] for r in rows],decode_tps=[r['decode_tps'] for r in rows],
                             faster_than_both_controls=bool(matched and all(bounds) and
                                                           bounds[1][0]>max(bounds[0][1],bounds[2][1]))))
    return dict(comparisons=outcomes,promoted=False,independent_validation_required=True)


def run_cohort(out,source,source_slabs,*,alternate,budget,prompt,life,files,host):
    if alternate not in (128,256) or budget not in BUDGETS or source['budget_mib']!=budget:
        raise ValueError('Choose exactly one alternate and its verified historical budget.')
    expected_sizes=[len(prompt.ids(text,thinking=False)) for _,text,_ in TASKS]
    if expected_sizes[-1]<1024 or any(not 0<x<=8192-256-32 for x in expected_sizes):
        raise ValueError('Fixed fixtures are outside the template-token envelope.')
    seen={source['instance_id']}; last_close=source['closed_at']; cohort=[]
    with (out/'cohort.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        for index,chunk in enumerate((512,alternate,512),1):
            directory=out/f'{index}-{chunk}'; directory.mkdir()
            logpath=directory/f'engine-8192-{chunk}-0.stderr.log'; admitted=False
            def emit(stage,**data): append_event(journal,stage=stage,index=index,chunk=chunk,**data)
            def reserved(observed):
                nonlocal admitted
                projected=project_start(source,observed)
                if observed['at']<last_close: raise RuntimeError('Reservation snapshot predates previous closure.')
                files.check()
                if host_facts()!=host: raise RuntimeError('Pinned host changed under reservation.')
                emit('admitted',sample=observed,**projected); admitted=True
            try:
                require_stopped(life.status()); project_start(source,sample())
                started=time.monotonic()
                engine=WorkspaceEngine(directory,prompt,8192,chunk,False,tier=TIER,stress_budget_mib=budget,
                    notice_ring_slots=256,notice_preflight=reserved,stress_deadline=started+1160,workspace_trial=True)
                with engine as worker:
                    if not admitted or worker.instance_id in seen: raise RuntimeError('Unbound admission or reused native instance.')
                    seen.add(worker.instance_id)
                    initial=bounded_read(logpath); counts=placement(initial,worker.info,budget,source_slabs)
                    profile_attestation(initial,'stock',None)
                    emit('ready',instance_id=worker.instance_id,ready_s=time.monotonic()-started,
                         argv=launch_evidence(worker,chunk,budget),**counts)
                    rows=[]
                    for (name,text,expected),template in zip(TASKS,expected_sizes):
                        result,before,after=infer(worker,text)
                        if result['prompt_ids']!=template: raise ValueError('Fixture tokenization changed.')
                        row=dict(_reduce(name,text,expected,result,8192,before,after),
                                 template_input=template,finish=result['finish'])
                        emit('case',observation=row); rows.append(row)
                    result,_,_=infer(worker,COMPOSITION)
                    actual,reused,output=(result[k] for k in ('prompt_actual','reused','completion'))
                    if not (number(actual,integer=True,minimum=1) and number(reused,integer=True) and reused<=actual
                            and number(output,integer=True) and output<=256): raise ValueError('Invalid composition counters.')
                    emit('composition',actual_output=output,sustained=output>=100,fresh_input=actual-reused,
                         reused_input=reused,finish=result['finish'],decode_tps=result['decode_tps'],prefill_tps=result['prefill_tps'])
                if worker.process.poll()!=0: raise RuntimeError('Owned workspace instance did not close cleanly.')
                require_stopped(life.status()); require_memory(sample()); files.check()
                if host_facts()!=host: raise RuntimeError('Pinned host changed during trial.')
                n,ram,vram,fault=worker.guard.summary()
                if fault or not number(n,integer=True,minimum=1) or not number(ram,minimum=1792) or not number(vram,minimum=1024):
                    raise RuntimeError('Final guard evidence or measured headroom failed.')
                log=bounded_read(logpath); profile_attestation(log,'stock',None)
                if placement(log,worker.info,budget,source_slabs)!=counts or (ssd:=final_ssd_report(logpath)) is None:
                    raise ValueError('Placement or final native counters missing.')
                last_close=time.time(); cohort.append(dict(chunk=chunk,cases=rows))
                emit('closed',closed_at=last_close,guard_samples=n,min_ram_mib=ram,min_vram_mib=vram,
                     final_ssd=ssd,stderr_sha256=sha(log))
            except BaseException as exc:
                emit('refused',error_type=type(exc).__name__); raise
        verdict=compare(cohort); append_event(journal,stage='verdict',**verdict)
        return verdict


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--budget',type=int,choices=BUDGETS,required=True)
    cli.add_argument('--chunk',type=int,choices=(128,256),required=True)
    cli.add_argument('--source-dir',type=Path,required=True)
    args=cli.parse_args()
    if 'workspace_trial' not in inspect.signature(Engine.__init__).parameters:
        cli.error('Pinned workspace-trial hook unavailable.')
    source_dir=args.source_dir.resolve(strict=True)
    if source_dir.parent!=OUT.resolve(): cli.error('Choose a closed ladder receipt directly below the benchmark directory.')
    source,conditions,digests=load_source(source_dir,TIER,args.budget)
    log=bounded_read(source_dir/f'balanced-{args.budget}'/TIER/'engine-8192-512-0.stderr.log')
    if sha(log)!=source['source_sha256']['stderr']: raise ValueError('Historical geometry changed.')
    life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    require_stopped(life.status()); project_start(source,sample()); host=host_facts()
    root=Path(__file__).resolve().parents[2]
    paths={TIER: DATA/'Qwen4-35B-A3B-Balanced.strata','engine':ENGINE,'ple':PLE,
           'tokenizer':DATA/'tokenizer/tokenizer.json','template':DATA/'tokenizer/chat_template.jinja',
           'build':ENGINE.parent/'BUILD.json','workload':root/'local_stack/civilian_tier_trial.py',
           'admission':root/'local_stack/civilian_admission.py','bench':OUT/'bench.py','driver':Path(__file__).resolve(),
           'warm_helper':OUT/'balanced_warm_trial.py','ring_helper':OUT/'compare_ring_at_boundary.py',
           'source_helper':OUT/'compare_notice_budget.py','fixture_helper':OUT/'balanced_30_trial.py'}
    paths.update({p.name:p for p in ENGINE.parent.glob('*.dll')})
    files=ArtifactSnapshot(paths); hashes=files.hashes(); verify_pins(conditions,hashes,host,TIER)
    out=OUT/datetime.now(timezone.utc).strftime('balanced-chunk-%Y%m%d-%H%M%SZ'); out.mkdir()
    with (out/'conditions.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        append_event(journal,source=source_dir.name,source_hashes=digests,source_native=source['source_sha256'],host=host,
            sha256=hashes,conditions=dict(CONDITIONS,budget_mib=args.budget,workload='balanced-chunk-v1'),
            chunks=(512,args.chunk,512),fixtures=[(n,sha(t.encode()),sha(e.encode())) for n,t,e in TASKS],
            composition_sha256=sha(COMPOSITION.encode()))
    print(run_cohort(out,source,slab_geometry(log),alternate=args.chunk,budget=args.budget,
                     prompt=VerbatimPrompt(),life=life,files=files,host=host),flush=True)


if __name__=='__main__':
    main()

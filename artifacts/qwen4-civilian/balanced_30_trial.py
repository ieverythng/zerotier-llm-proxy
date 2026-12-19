"""One cold, pinned Balanced arm: stock, PLE mmap, or an explicitly pinned upgrade."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

from bench import Engine
from balanced_warm_trial import (BUDGET, CASES, SLOTS, TIER, BalancedEngine, VerbatimPrompt,
    bind_capacity, infer, placement, profile_attestation, rate_bounds, sha, slab_geometry, startup_chunks)
from compare_notice_budget import append_event, bounded_read, number
from compare_ring_at_boundary import CONDITIONS, load_source, project_start, verify_pins
from compare_stock_tiers import (ArtifactSnapshot, DATA, ENGINE, HOST, OUT, PLE, StackLifecycle,
    final_ssd_report, host_facts, require_memory, require_stopped, sample)
from local_stack.civilian_tier_trial import _reduce

TARGET = 30
_WORDS = 'vellum maple cedar quartz clover sandal linen amber mica fern orchid willow bronze coral heather flint hazel granite pine yarrow anise birch elm juniper'.split()
TRANSFORM = ('transform', 'Sort these words alphabetically. For each sorted word print one line as `Item 01: word.`, '
             'using a two-digit ascending number from 01. Keep the final period on each line. Output only the numbered lines.\n\n'+' '.join(_WORDS),
             '\n'.join(f'Item {i:02}: {word}.' for i,word in enumerate(sorted(_WORDS),1)))
TASKS = CASES + (TRANSFORM,)
COMPOSITION = 'In at least 125 words, write an original scene about two neighbors restoring an old clock. Use your own characters and events. Write only the story.'
_HEX = re.compile(r'[a-f0-9]{64}')
_UPGRADE_EXE = 'strata-q4-lite.exe'


def upgrade_pins(manifest, expected_sha, trial_root):
    if not isinstance(expected_sha,str) or not _HEX.fullmatch(expected_sha):
        raise ValueError('Provide the lead-pinned manifest SHA-256.')
    manifest=manifest.resolve(strict=True)
    if not manifest.is_relative_to(trial_root.resolve(strict=True)):
        raise ValueError('Upgrade manifest must be inside the staged trial directory.')
    raw=bounded_read(manifest)
    if sha(raw)!=expected_sha:
        raise ValueError('Upgrade manifest digest differs from the explicit pin.')
    data=json.loads(raw)
    pins=data.get('sha256')
    if data.get('version')!='0.1.76' or not isinstance(pins,dict):
        raise ValueError('Invalid upgrade manifest.')
    folder=manifest.parent
    dlls={p.name for p in folder.iterdir() if p.suffix.lower()=='.dll' and p.is_file()}
    if not dlls or set(pins)!={_UPGRADE_EXE,'BUILD.json',*dlls}:
        raise ValueError('Manifest must cover the exact executable, build and complete DLL set.')
    paths={}
    for name,digest in pins.items():
        path=folder/name
        if path.is_symlink() or path.resolve(strict=True).parent!=folder or not isinstance(digest,str) or not _HEX.fullmatch(digest):
            raise ValueError('Invalid staged runtime artifact pin.')
        paths['upgrade/'+name]=path
    return paths|{'upgrade/manifest':manifest}, {'upgrade/'+k:v for k,v in pins.items()}|{'upgrade/manifest':expected_sha}


class ArmEngine(BalancedEngine):
    def __init__(self, directory, prompt, *, arm, executable, preflight):
        if arm not in ('stock','mmap','upgrade','nv8211') or ((arm in ('upgrade','nv8211')) != (executable!=ENGINE)):
            raise ValueError('Engine selection does not match the fixed arm.')
        self.arm,self.executable=arm,executable
        super().__init__(directory,prompt,profile=None,preflight=preflight)

    def cap_trial_expert_vram(self):
        return self.arm in ('stock','upgrade','nv8211') and getattr(self,'cap_cohort',False)

    def engine_executable(self):
        return self.executable

    def ple_io_arg(self):
        return 'mmap' if self.arm=='mmap' else 'direct'

    def trial_environment(self):
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith('STRATA_')}
        if self.arm=='nv8211':
            env['STRATA_NV8211']='1'
        return env


def native_receipt(worker, executable, arm, log):
    argv=worker.process.args
    mode='mmap' if arm=='mmap' else 'direct'
    expected={'--ple-io':mode,'--model':str(worker.pack),'--ple-gguf':str(PLE),'--max-ctx':'8192',
              '--ram-budget-mib':str(BUDGET),'--ring-slots':str(SLOTS),'--parallel':'1','--kv':'int8',
              '--chunk':'512','--usage-profile':'off','--ram-reserve-mib':'3277','--vram-reserve':'2048'}
    if not isinstance(argv,(list,tuple)) or not argv or Path(argv[0])!=executable or any(
            argv.count(k)!=1 or argv.index(k)+1>=len(argv) or argv[argv.index(k)+1]!=v for k,v in expected.items()):
        raise ValueError('Owned native launch argv differs from the trial contract.')
    mapped=b'PLE table: mapped in RAM' in log
    if b'PLE table: the lock in RAM failed' in log or (mode=='direct' and mapped):
        raise ValueError('Native PLE diagnostics conflict with the requested mode.')
    return dict(native_argv=list(argv),ple_mode=mode,ple_evidence='native mmap diagnostic' if mapped else 'exact owned launch argv only',
                requested_child_nv8211=arm=='nv8211')


def summarize(rows, diagnostic):
    hits=[]
    for row,(name,prompt,answer) in zip(rows,TASKS,strict=True):
        bounds=rate_bounds(row)
        exact=(row['case']==name and row['prompt_sha256']==sha(prompt.encode()) and row['correct'] is True
               and row['answer_sha256']==row['expected_sha256']==sha(answer.encode()) and row['finish']=='stop'
               and row['reused_input']==0 and 0<row['fresh_input']==row['actual_input']==row['template_input'])
        hits.append(dict(case=name,exact_fresh=exact,decode_tps=row['decode_tps'],
                         threshold_verified=bool(exact and bounds and bounds[0]>=TARGET)))
    return dict(cases=hits,target_decode_tps=TARGET,candidate=all(r['threshold_verified'] for r in hits),
                composition_sustained=diagnostic['actual_output']>=100,matched_control_comparison_required=True,promoted=False)


def run_arm(out,source,*, arm,executable,prompt,life,files,host):
    admitted=False
    with (out/'stages.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        def emit(stage, **data):
            append_event(journal,stage=stage,arm=arm,**data)
        def preflight(observed):
            nonlocal admitted
            projection=project_start(source,observed)
            files.check()
            if host_facts()!=host:
                raise RuntimeError('Host identity changed under reservation.')
            emit('admitted',sample=observed,**projection)
            admitted=True
        try:
            require_stopped(life.status()); project_start(source,sample())
            start=time.monotonic()
            trial=ArmEngine(out,prompt,arm=arm,executable=executable,preflight=preflight)
            trial.cap_cohort=source.get('cap_cohort',False)
            with trial as worker:
                if not admitted or worker.instance_id==source['instance_id']:
                    raise RuntimeError('Cold startup was not bound to reservation.')
                path=out/'engine-8192-512-0.stderr.log'
                initial=bounded_read(path); counts=placement(initial,worker.info)
                capacity=bind_capacity(initial,counts,source,'stock')
                profile_attestation(initial,'stock',None)
                emit('ready',instance_id=worker.instance_id,readiness_s=time.monotonic()-start,
                     **counts,**capacity,**native_receipt(worker,executable,arm,initial))
                rows=[]
                for name,text,expected in TASKS:
                    result,before,after=infer(worker,text)
                    row=dict(_reduce(name,text,expected,result,8192,before,after),
                             finish=result['finish'],template_input=result['prompt_ids'])
                    emit('case',observation=row); rows.append(row)
                result,_,_=infer(worker,COMPOSITION)
                diagnostic={k:result[k] for k in ('prefill_tps','decode_tps','prefill_ms','decode_ms','first_token_s','wall_s','finish')}
                total,reused,output=(result[k] for k in ('prompt_actual','reused','completion'))
                if not (number(total,integer=True,minimum=1) and number(reused,integer=True) and reused<=total
                        and number(output,integer=True) and output<=256):
                    raise ValueError('Composition token counters are invalid.')
                diagnostic.update(actual_output=output,actual_input=total,fresh_input=total-reused,reused_input=reused)
                emit('composition',observation=diagnostic)
            if worker.process.poll()!=0:
                raise RuntimeError('Owned trial did not close cleanly.')
            require_stopped(life.status()); require_memory(sample()); files.check()
            if host_facts()!=host:
                raise RuntimeError('Host identity changed before closure.')
            n,ram,vram,fault=worker.guard.summary()
            if fault or not number(n,integer=True,minimum=1) or not number(ram,minimum=1792) or not number(vram,minimum=1024):
                raise RuntimeError('Watchdog failed or measured headroom fell below cushion.')
            log=bounded_read(path)
            profile_attestation(log,'stock',None)
            native=native_receipt(worker,executable,arm,log)
            if placement(log,worker.info)!=counts or (ssd:=final_ssd_report(path)) is None:
                raise ValueError('Final native placement or SSD evidence unavailable.')
            emit('closed',guard_samples=n,min_ram_mib=ram,min_vram_mib=vram,final_ssd=ssd,stderr_sha256=sha(log),
                 ple_mode=native['ple_mode'],ple_evidence=native['ple_evidence'])
            verdict=summarize(rows,diagnostic); emit('verdict',**verdict)
            return verdict
        except BaseException as exc:
            emit('refused',error_type=type(exc).__name__)
            raise


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--arm',choices=('stock','mmap','upgrade','nv8211'),required=True)
    cli.add_argument('--source-dir',type=Path,required=True)
    cli.add_argument('--cap-cohort',action='store_true',help='Use identical 9972 MiB expert allocation for cross-version controls.')
    cli.add_argument('--upgrade-manifest',type=Path)
    cli.add_argument('--upgrade-manifest-sha256')
    args=cli.parse_args()
    upgraded = args.arm in ('upgrade','nv8211')
    if upgraded!=bool(args.upgrade_manifest and args.upgrade_manifest_sha256) or (
            not upgraded and (args.upgrade_manifest or args.upgrade_manifest_sha256)):
        cli.error('Upgrade and nv8211 require both explicit manifest inputs; stock and mmap do not accept them.')
    if any(not callable(getattr(Engine,k,None)) for k in ('engine_executable','ple_io_arg','trial_environment')):
        cli.error('Pinned runner hooks unavailable.')
    folder=args.source_dir.resolve(strict=True)
    if folder.parent!=OUT.resolve():
        cli.error('Select a closed ladder receipt directly below the benchmark directory.')
    source,conditions,digests=load_source(folder,TIER,BUDGET)
    log=bounded_read(folder/'balanced-4608'/TIER/'engine-8192-512-0.stderr.log')
    if sha(log)!=source['source_sha256']['stderr']:
        raise ValueError('Source placement evidence changed.')
    source=dict(source,chunks=startup_chunks(log),slabs=slab_geometry(log))
    if args.cap_cohort:
        if args.arm=='mmap': cli.error('mmap is not a capped-cohort arm.')
        cap_log=bounded_read(OUT/'balanced-30-upgrade-20261207-212458Z/engine-8192-512-0.stderr.log')
        if sha(cap_log)!='6104a130ff76d6581cf373dfca139da3ebb32089f7d5807ff8037686db01f652' or startup_chunks(cap_log)!=(4986,9320):
            raise ValueError('Observation for fixed 9972 MiB expert cohort changed.')
        source=dict(source,chunks=startup_chunks(cap_log),slabs=slab_geometry(cap_log),effective_ssd_experts=3099,cap_cohort=True)
    life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    require_stopped(life.status()); project_start(source,sample())
    host=host_facts(); root=Path(__file__).resolve().parents[2]
    paths={TIER: DATA/'Qwen4-35B-A3B-Balanced.strata','engine':ENGINE,'ple':PLE,
           'tokenizer':DATA/'tokenizer/tokenizer.json','template':DATA/'tokenizer/chat_template.jinja',
           'build':ENGINE.parent/'BUILD.json','workload':root/'local_stack/civilian_tier_trial.py',
           'admission':root/'local_stack/civilian_admission.py','bench':OUT/'bench.py','driver':Path(__file__).resolve(),
           'warm_helper':OUT/'balanced_warm_trial.py','ring_helper':OUT/'compare_ring_at_boundary.py',
           'source_helper':OUT/'compare_notice_budget.py'}
    paths.update({p.name:p for p in ENGINE.parent.glob('*.dll')})
    executable,pins=ENGINE,{}
    if upgraded:
        artifacts,pins=upgrade_pins(args.upgrade_manifest,args.upgrade_manifest_sha256,DATA/'engine-0.1.76-trial')
        paths.update(artifacts); executable=artifacts['upgrade/'+_UPGRADE_EXE]
    files=ArtifactSnapshot(paths); hashes=files.hashes()
    # The old ladder authenticates the old DLL set, while the independent publisher
    # manifest below authenticates every upgrade DLL. Keep the two namespaces distinct.
    verify_pins(conditions,{k:v for k,v in hashes.items() if not k.startswith('upgrade/')},host,TIER)
    if any(hashes.get(k)!=v for k,v in pins.items()):
        raise ValueError('Upgrade staged file differs from its manifest pin.')
    out=OUT/datetime.now(timezone.utc).strftime('balanced-30-'+args.arm+'-%Y%m%d-%H%M%SZ'); out.mkdir()
    with (out/'conditions.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        append_event(journal,arm=args.arm,source=folder.name,source_hashes=digests,source_native=source['source_sha256'],
                     sha256=hashes,host=host,conditions=dict(CONDITIONS,budget_mib=BUDGET,
                     ple_io='mmap' if args.arm=='mmap' else 'direct',workload='balanced-30-v1'),
                     fixtures=[(n,sha(p.encode()),sha(e.encode())) for n,p,e in TASKS],composition_sha256=sha(COMPOSITION.encode()))
    print(run_arm(out,source,arm=args.arm,executable=executable,prompt=VerbatimPrompt(),life=life,files=files,host=host),flush=True)


if __name__=='__main__':
    main()

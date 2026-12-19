"""One cold 8K stock text session per tier. No stop, restart, fallback or profile changes."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

from bench import DATA, ENGINE, HOST, OUT, PLE, Engine, Prompt, StackLifecycle, sample
from local_stack.civilian_admission import EARLY_ABORT, require_memory, require_stopped
from local_stack.civilian_measure import ArtifactSnapshot, host_facts
from local_stack.civilian_tier_trial import run_tier

# Publisher LFS SHA-256s at e41f3637798568c4e0f7844bf14c217bbbe0f69e.
PACKS = {'Compact':'57bd0ebba1813cbbc0677803fe63ea35a09bb6131273da765a8a2dde979a4829',
         'Balanced':'8f2ee55fe78b42653909e2d21caa8a120e7e9cf055b4af30506b2beca1340be7',
         'Ultra':'63c6473c4e561457590e9b209ad6b0366011a60fdec12f6d74781e2bb2205438'}
PINS = {**PACKS, 'engine':'af1872b84fdc3b372bcf4bffacc71ea1a866d510a95266d012186f2255c32e34',
        'ple':'2d98fe1c307fa80497dfc5e10ac47afddee0154a210f420431fe51831cda2c60',
        'template':'33d8fe1cbc49b3320af4afe54b00b9cb14dbf26745e2284fa601bbf46eb958e0',
        'tokenizer':'acfb8b5f1aefe5b6705cb33f4bd82e0525efcd6c26658f26a15397696983262e'}


STRESS_SECONDS = 1160  # Reserve the remainder of ~20 min for process cleanup and evidence.
SSD_REPORT = re.compile(rb'SSD tier: (\d+) layer calls, (\d+) ring hits, (\d+) reads \((\d+\.\d+) GiB\), (\d+\.\d+) s waiting')


def stress_plan(arm, holdout_budget=None):
    if arm not in ('baseline', 'challenger', 'holdout') or (holdout_budget is not None and arm != 'holdout'):
        raise ValueError('Holdout RAM budget applies only to the holdout arm.')
    if holdout_budget not in (None, 1536, 2048):
        raise ValueError('Unknown holdout RAM budget.')
    if arm == 'holdout':
        return ('Ultra', 'Balanced'), holdout_budget or 1536, 1
    return ('Balanced', 'Ultra'), 1536 if arm == 'baseline' else 2048, 0


def final_ssd_report(logpath):
    """The pinned build prints startup and final reports with identical labels."""
    with logpath.open('rb') as log:
        log.seek(max(0, log.seek(0, os.SEEK_END) - 65536))
        reports = list(SSD_REPORT.finditer(log.read(65536)))
    if len(reports) < 2:
        return None  # Do not mistake just the startup snapshot for a final total.
    layer_calls, hits, reads, gib, wait = reports[-1].groups()
    return dict(layer_calls=int(layer_calls), ring_hits=int(hits), reads=int(reads),
                read_gib=float(gib), wait_s=float(wait))


def run_stress_tier(directory, tier, *, arm, budget, repeat, prompt, life, files, hashes, host, workload, notice_ladder=False, notice_ring_slots=None, notice_preflight=None):
    if arm=='notice-holdout' and (type(repeat) is not int or repeat!=1 or notice_ring_slots!=256 or
                                     (tier,budget) not in {('Balanced',2048),('Balanced',4608),('Ultra',2048),('Ultra',4096)}):
        raise ValueError('Holdout requires the frozen fixture and previously tested placements.')
    ring_trial = arm in ('notice-ring','notice-holdout')
    if ring_trial != (notice_ring_slots is not None) or ring_trial != callable(notice_preflight) or (ring_trial and (type(notice_ring_slots) is not int or notice_ring_slots not in (256,384))):
        raise ValueError('Ring arm requires fixed slot count and physical preflight.')
    ring_slots = notice_ring_slots if ring_trial else 256
    if type(notice_ladder) is not bool or notice_ladder != (arm=='notice-ladder'):
        raise ValueError('Notice ladder requires its own explicit bounded arm.')
    folder = directory / tier
    folder.mkdir()
    with (folder / 'stages.jsonl').open('x', encoding='utf-8', newline='\n') as journal:
        def emit(stage, **payload):
            journal.write(json.dumps(dict(stage=stage, tier=tier, arm=arm, **payload), allow_nan=False) + '\n')
            journal.flush()
            os.fsync(journal.fileno())

        engine = None
        try:
            require_stopped(life.status())
            require_memory(sample(), startup=True)
            files.check()
            if host_facts() != host:
                raise RuntimeError('Deployment identity changed before stress tier.')
            binding = {}
            if notice_ladder or ring_trial:
                observed = sample(); started_at = time.time()
                require_memory(observed, startup=True, now=started_at)
                if ring_trial: notice_preflight(observed)
                binding = dict(start_snapshot=observed, started_at=started_at)
            start = time.monotonic()
            emit('admitted', repeat=repeat, context=8192, output_ceiling=256,
                 ram_budget_mib=budget, ring_slots=ring_slots, weights_sha256=hashes[tier], **binding)
            engine = Engine(folder, prompt, 8192, 512, False, tier=tier, stress_budget_mib=budget,
                            stress_deadline=start + STRESS_SECONDS, notice_ladder=notice_ladder,
                            notice_ring_slots=notice_ring_slots, notice_preflight=notice_preflight)
            with engine as worker:
                emit('ready', readiness_s=time.monotonic()-start, instance_id=worker.instance_id,
                     info=worker.info, ready=worker.ready)
                workload(worker, sample, lambda row: emit('case', observation=row), repeat=repeat)
            if worker.process.poll() != 0:
                raise RuntimeError('Owned native engine did not exit cleanly.')
            require_stopped(life.status())
            require_memory(sample())
            n, ram, vram, fault = worker.guard.summary()
            if not n or fault or ram < EARLY_ABORT[0] or vram < EARLY_ABORT[1]:
                raise RuntimeError('Native memory watchdog did not remain healthy.')
            files.check()
            if host_facts() != host:
                raise RuntimeError('Deployment identity changed during stress tier.')
            ssd = final_ssd_report(folder / 'engine-8192-512-0.stderr.log')
            emit('final', elapsed_s=time.monotonic()-start, guard_samples=n, min_ram_mib=ram,
                 min_vram_mib=vram, final_ssd=ssd, **({'closed_at':time.time(),'guard_reason':fault} if notice_ladder or ring_trial else {}))
            print(f'{tier} {arm}: guard samples={n}, min RAM/VRAM={ram:g}/{vram:g} MiB, final SSD={ssd}', flush=True)
        except BaseException as exc:
            emit('stopped', error_type=type(exc).__name__, later_tiers='not attempted')
            raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--confirmed-three-tiers',action='store_true')
    mode.add_argument('--confirmed-nvme-pair',action='store_true',help='Test Balanced and Ultra separately with a smaller SSD staging ring.')
    mode.add_argument('--stress-nvme', choices=('baseline', 'challenger', 'holdout'))
    parser.add_argument('--holdout-budget', type=int, choices=(1536, 2048))
    args = parser.parse_args()
    arm, nvme = args.stress_nvme, args.confirmed_nvme_pair
    if args.holdout_budget is not None and arm != 'holdout':
        parser.error('--holdout-budget requires --stress-nvme holdout')
    if arm:
        from local_stack.civilian_stress import run_stress
        tiers, budget, repeat = stress_plan(arm, args.holdout_budget)
    else:
        tiers=('Balanced','Ultra') if nvme else tuple(PACKS)
    life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    require_stopped(life.status());require_memory(sample(),startup=True)
    host=host_facts();paths={tier:DATA/f'Qwen4-35B-A3B-{tier}.strata' for tier in PACKS}
    paths.update(engine=ENGINE,ple=PLE,tokenizer=DATA/'tokenizer/tokenizer.json',template=DATA/'tokenizer/chat_template.jinja',
                 build=ENGINE.parent/'BUILD.json',launcher=Path(__file__),workload=Path(__file__).resolve().parents[2]/'local_stack/civilian_tier_trial.py',
                 bench=OUT/'bench.py',admission=Path(__file__).resolve().parents[2]/'local_stack/civilian_admission.py')
    if arm:
        modules = Path(__file__).resolve().parents[2] / 'local_stack'
        paths.update({name: modules / f'{name}.py' for name in ('civilian_stress', 'civilian_onboarding')})
    paths.update({p.name:p for p in ENGINE.parent.glob('*.dll')})
    print('Verifying offline pinned pack, engine and side files before GPU startup.',flush=True)
    files=ArtifactSnapshot(paths);hashes=files.hashes()
    if any(hashes[k]!=v for k,v in PINS.items()):raise ValueError('Pinned hash mismatch; no tier started.')
    directory=OUT/datetime.now(timezone.utc).strftime('tier-run-%Y%m%d-%H%M%SZ');directory.mkdir()
    def save(name,data):
        with (directory/name).open('x',encoding='utf-8') as f:json.dump(data,f,indent=2,allow_nan=False)
    conditions = dict(host=host,sha256=hashes,context=8192,chunk=512,kv='int8',slots=1,vision=False,temperature=0,seed=13,
                      tiers=tiers,expert_ram_budget_mib=1536 if nvme else 'auto',ssd_ring_slots=256 if nvme else 1024,
                      output_ceiling=256,ple_io='direct',ram_reserve_mib=3277,vram_reserve_mib=2048,source_revision='e41f3637798568c4e0f7844bf14c217bbbe0f69e')
    if arm:
        conditions.update(arm=arm,repeat=repeat,expert_ram_budget_mib=budget,ssd_ring_slots=256,
                          tier_work_deadline_s=STRESS_SECONDS,max_call_s=180,thinking=False,
                          cold_scope='one new native instance per tier; OS cache not flushed')
    save('conditions.json',conditions)
    prompt=Prompt()
    if arm:
        for tier in tiers:
            run_stress_tier(directory,tier,arm=arm,budget=budget,repeat=repeat,prompt=prompt,life=life,
                            files=files,hashes=hashes,host=host,workload=run_stress)
        print(f'Finished stress arm {arm}. Evidence: {directory.name}',flush=True)
        return
    refused=[]
    for tier in tiers:
        require_stopped(life.status());require_memory(sample(),startup=True);files.check()
        if host_facts()!=host:raise RuntimeError('Deployment identity changed; refusing next tier.')
        folder=directory/tier;folder.mkdir();start=time.monotonic();engine=Engine(folder,prompt,8192,512,False,tier=tier,nvme_trial=nvme)
        print(f'{tier}: checking native reservation and startup.',flush=True)
        try:
            with engine:
                ready_s=time.monotonic()-start
                result=run_tier(engine,sample);files.check()
                if host_facts()!=host:raise RuntimeError('Deployment changed during trial.')
                result.update(tier=tier,instance_id=engine.instance_id,weights_sha256=hashes[tier],readiness_s=ready_s,info=engine.info,ready=engine.ready)
            if engine.process.poll() is None:raise RuntimeError('Owned native engine did not exit.')
            require_stopped(life.status());save(tier+'.json',result)
            for row in result['cases']:
                print(tier,row['case'],{k:row[k] for k in ('correct','actual_input','actual_output','decode_tps','first_token_s','min_ram_mib','min_vram_mib')},flush=True)
        except (RuntimeError, ValueError, OSError) as exc:
            failure={'tier':tier,'error':str(exc)[:320],'later_tiers':'not attempted'}
            if engine.guard:
                n,ram,vram,fault=engine.guard.summary()
                if n:failure.update(guard_samples=n,min_ram_mib=ram,min_vram_mib=vram,guard_reason=fault)
            logpath=folder/'engine-8192-512-0.stderr.log'
            allocation_failure=(nvme and str(exc)=='native engine stopped: EOF' and not hasattr(engine,'ready')
                                and engine.process is not None and engine.process.poll() is not None
                                and engine.guard is not None and n>0 and not fault and logpath.exists()
                                and 'elastic experts: the driver could not pin RAM' in logpath.read_text(errors='replace')[-8192:])
            if allocation_failure:
                require_stopped(life.status());require_memory(sample(),startup=True);files.check()
                failure['later_tiers']='independent fresh admission';refused.append(tier)
                save(tier+'-refused.json',failure);print(failure,flush=True);continue
            save('stopped.json',failure);print(failure,flush=True);raise
    print('Finished all requested tiers. Allocation refusals:',refused,'; shared host stopped.',flush=True)


if __name__=='__main__':main()

"""Private Balanced context experiment; default is offline planning, never serving."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from balanced_console import BASE, SOURCE, paths
from balanced_warm_trial import VerbatimPrompt, profile_attestation, sha, slab_geometry, startup_chunks
from bench import Engine, HOST, OUT, StackLifecycle, sample
from compare_notice_budget import append_event, bounded_read, placement
from compare_ring_at_boundary import gpu_count, load_source, project_start, verify_pins
from compare_stock_tiers import ArtifactSnapshot, host_facts, require_memory, require_stopped

BUDGET, TARGET = 2048, 16384
PLAN = (8192, TARGET, 32768, 65536, 100352)
# 10,560 bytes/position (INT8; see docs/knowledge/qwen4-architecture-dossier.md).
# Round up to 16 KiB, charge both pools plus scratch. No credit for eviction or more free memory.
DEBIT = (TARGET-8192)*16//1024 + 256
RAM, VRAM = 2048, 1280


class ContextEngine(Engine):
    private_context_trial = True

    def trial_environment(self):
        return {k:v for k,v in os.environ.items() if not k.upper().startswith('STRATA_')}


def projection(source, observed):
    p = project_start(source, observed)
    ram, vram = p['projected_ram_mib']-DEBIT, p['projected_vram_mib']-DEBIT
    if ram < RAM or vram < VRAM:
        raise RuntimeError('Insufficient projected physical memory after KV and scratch debit.')
    return dict(after_debit_ram_mib=ram, after_debit_vram_mib=vram)


def fixture(tokenize, nonce):
    keys = ('Amber','Birch','Cedar')
    values = [sha((nonce+k).encode())[:8].upper() for k in keys]
    records = [f'Shelf {i}: folded linen, counted and sealed.\n' for i in range(2048)]
    def build(n):
        lines = records[:n]
        for k,v,f in zip(keys,values,(.1,.5,.9)):
            lines[int(n*f)] = f'{k} register seal: {v}\n'
        return ''.join(lines)+'Return only the Amber, Birch and Cedar seals in that order, separated by single spaces.'
    lo, hi = 10, len(records)
    while lo < hi:
        mid = (lo+hi)//2
        if len(tokenize(build(mid))) < 14500: lo = mid+1
        else: hi = mid
    text = build(lo); count = len(tokenize(text))
    positions = [len(tokenize(text.split(k+' register seal:')[0])) for k in keys]
    if not (14000 <= count <= TARGET-288 and len(set(values))==3 and
            all(abs(p/count-f)<.05 for p,f in zip(positions,(.1,.5,.9)))):
        raise ValueError('Planted independent seals are not at the required token depths.')
    return text, ' '.join(values), count, positions


def private_run_directory(env_name, basename_digest):
    """Locate the original private run without storing its opaque ID in source."""
    value = os.environ.get(env_name)
    if not value or not Path(value).is_absolute() or not Path(value).is_dir():
        raise FileNotFoundError(f'Stage the private run and set {env_name} to its absolute directory.')
    folder = Path(value).resolve()
    if not re.fullmatch(r'private-context-[0-9a-f]{32}', folder.name) or sha(folder.name.encode()) != basename_digest:
        raise ValueError('Private run directory identity mismatch.')
    return folder


def reference_16k_folder():
    return private_run_directory('WATSON_BALANCED_CONTEXT_EVIDENCE', '28b786ccc357636e0322e93cac69c26472e231cf0edf2eb24a61f2bdf2b88d14')


def reference_16k(source, host, hashes):
    # First private run stopped BEFORE inference. Its only evidentiary use is cold placement.
    folder = reference_16k_folder()
    journal=bounded_read(folder/'stages.jsonl'); log=bounded_read(folder/'engine-16384-512-0.stderr.log')
    if sha(journal)!='ed2295f4546a76a90f3f3d3220c8c39912f43e736215856479e523fbfd4884ee' or sha(log)!='987eb9c55a9c938707678424940eef89973be243fb4c3ac240d1735206af3442':
        raise ValueError('Private cold-placement evidence changed.')
    first,_,last=map(json.loads,journal.splitlines());slabs=slab_geometry(log);chunks=startup_chunks(log)
    if (first['host']!=host or first['sha256']!=hashes or last['stage']!='refused' or
        source['budget_mib']!=BUDGET or first['budget_mib']!=BUDGET or first['context']!=TARGET or
        placement(log,BUDGET)!=(4685,False) or chunks!=(4985,9320) or sum(n for _,n,_ in slabs)!=4833):
        raise ValueError('Private 16K cold placement does not match this run.')
    return dict(vram_experts=4833,effective_ssd_experts=4685,slabs=slabs,chunks=chunks)


def ready_evidence(worker, log, source):
    disk,backoff = placement(log,BUDGET)
    gpu = gpu_count({'info':worker.info})
    profile_attestation(log,'stock',None)
    kv = re.findall(rb'^kv: ([\d.]+) of ([\d.]+) GiB mapped under 40 pools ',log,re.M)
    if ('slabs' in source and (slab_geometry(log)!=source['slabs'] or startup_chunks(log)!=source['chunks'] or kv!=[(b'0.12',b'0.20')])):
        raise ValueError('Cold 16K slab, chunk or KV geometry drifted.')
    if len(kv)!=1 or backoff or disk!=source['effective_ssd_experts'] or gpu!=source['vram_experts']:
        raise ValueError('Unverified KV, backed-off or unmatched physical placement.')
    mapped,total = map(float,kv[0])
    # Native reports GiB to 2 decimals: round the upper/lower bounds outwards.
    if (not 0 < mapped <= total or total+.005 < TARGET*10560/2**30 or
            (total+.005-(.12-.005))*1024 > DEBIT-256):
        raise ValueError('Native KV ceiling exceeds the estimated increment from 8K.')
    observed = sample(); require_memory(observed)
    remaining = math.ceil((total-mapped+.01)*1024)+256
    if observed['ram_mib'] < RAM+remaining or observed['vram_mib'] < VRAM+remaining:
        raise RuntimeError('Insufficient observed READY headroom for remaining KV and scratch.')
    return dict(sample=observed, mapped_gib=mapped, total_gib=total, disk=disk, gpu=gpu)


def score(res, expected, count):
    return (14000 <= count <= TARGET-288 and res['prompt_ids']==res['prompt_actual']==count and
            res['reused']==0 and res['text']==expected and res['finish'] in ('eos','stop') and
            0 < res['completion'] <= 256)


def trial(source, conditions, digests):
    from importlib.metadata import version
    if Path(sys.executable).resolve()!=BASE or (version('tokenizers'),version('jinja2'))!=('0.22.1','3.1.6'):
        raise ValueError('Use staged base Python and tokenizer.')
    life = StackLifecycle(registry_path=HOST/'config/models.json', state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    require_stopped(life.status()); projection(source,sample())
    files = ArtifactSnapshot(paths()); host = host_facts(); hashes = files.hashes()
    verify_pins(conditions,hashes,host,'Balanced')
    cold = reference_16k(source, host, hashes)
    prompt = VerbatimPrompt(); nonce = uuid.uuid4().hex
    text,expected,count,positions = fixture(prompt.ids,nonce)
    folder = OUT/('private-context-'+nonce); folder.mkdir()
    print(folder,flush=True)
    with (folder/'stages.jsonl').open('x',encoding='utf-8') as journal:
        def emit(stage, **data): append_event(journal,stage=stage,elapsed_s=time.monotonic()-start,**data)
        def reserved(observed):
            projection(source,observed); files.check()
            if paths()!=files.paths or host_facts()!=host: raise RuntimeError('Host or binaries changed.')
            now = sample(); emit('reserved',sample=now,projection=projection(source,now))
        start = time.monotonic()
        emit('start',at=time.time(),context=TARGET,budget_mib=BUDGET,timeout_s=1780,host=host,sha256=hashes,
             source_digests=digests,nonce=nonce,template_tokens=count,depths=positions,fixture_sha256=sha(text.encode()))
        try:
            engine = ContextEngine(folder,prompt,TARGET,512,False,tier='Balanced',stress_budget_mib=BUDGET,
                    notice_ring_slots=256,notice_preflight=reserved,stress_deadline=start+1780)
            logpath = folder/f'engine-{TARGET}-512-0.stderr.log'
            with engine as worker:
                files.check(); initial = ready_evidence(worker,bounded_read(logpath),cold)
                emit('ready',info=worker.info,ready=worker.ready,argv=worker.process.args,instance=worker.instance_id,**initial)
                res = worker.infer(text,cap=256,timeout=1780)
                exact = score(res,expected,count)
                emit('observed',correct=exact,answer_sha256=sha(res['text'].encode()),
                     **{k:v for k,v in res.items() if k!='text'})
            n,ram,vram,reason = worker.guard.summary(); files.check()
            final = bounded_read(logpath)
            if (not exact or reason or not n or ram<RAM or vram<VRAM or worker.process.poll()!=0 or
                    placement(final,BUDGET)!=(cold['effective_ssd_experts'],False) or slab_geometry(final)!=cold['slabs'] or startup_chunks(final)!=cold['chunks'] or host_facts()!=host):
                raise RuntimeError('Recall, placement, closure or physical cushion not verified.')
            emit('closed',closed_at=time.time(),min_ram_mib=ram,min_vram_mib=vram,guard_samples=n,
                 stderr_sha256=sha(final),passed_fixture=True,next_rung_admitted=False,serving_change=False)
        except BaseException as exc:
            emit('refused',at=time.time(),error_type=type(exc).__name__); raise


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    opts = cli.add_mutually_exclusive_group()
    opts.add_argument('--dry-run',action='store_true'); opts.add_argument('--confirmed-private-16k',action='store_true')
    args = cli.parse_args(); source,conditions,digests = load_source(SOURCE,'Balanced',BUDGET)
    baseline = SOURCE/'balanced-2048/Balanced/engine-8192-512-0.stderr.log'
    if re.findall(rb'^kv: (.*) GiB mapped under 40 pools ',bounded_read(baseline),re.M) != [b'0.12 of 0.12']:
        raise ValueError('Missing the fully mapped 8K physical KV baseline used for the debit.')
    if args.confirmed_private_16k: return trial(source,conditions,digests)
    print(json.dumps(dict(plan=PLAN,only_trial_target=TARGET,qualified_by_this_plan=[],budget_mib=BUDGET,
        min_fresh_input=14000,extra_charge_per_pool_mib=DEBIT,net_reserve_mib=[RAM,VRAM],
        required_start_ram_mib=math.ceil(source['start_snapshot']['ram_mib']-source['min_ram_mib']+RAM+DEBIT),
        required_start_vram_mib=math.ceil(source['start_snapshot']['vram_mib']-source['min_vram_mib']+VRAM+DEBIT),
        source_peak_basis='8192 positions, short actual input',status='offline plan only; later rungs require reviewed predecessor measurements')))


if __name__=='__main__': main()

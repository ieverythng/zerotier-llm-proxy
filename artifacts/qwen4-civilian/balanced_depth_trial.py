"""Private stock Balanced depth diagnostic. No native launch without --run."""
import argparse
import json
import math
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parent))  # trusted sibling modules even under staged Python -I

TARGETS = (16384, 32768, 65536, 81920, 100352)
CAP = 256
INITIAL = 8192
BUDGET = 2048
VRAM_CAP = '8.0'
GIB = 1024**3
KV_BYTES = 10560
KV_UPPER_BYTES = 16384
SCRATCH = 256
HOST_OVERHEAD = 256
CAL_SHA256 = 'f379bea1ecdb7833dca2c8227b5aa5f55b9ea010ed733252f2da7b90cb03a46a'
DEADLINES = {16384:1800, 32768:3600, 65536:7200, 81920:7200, 100352:10800}


def number(value, lower=0, upper=10**12):
    return type(value) in (int, float) and lower <= value <= upper


def prestart(ctx, prior, sample, target):
    """Use measured 16K peaks; credit neither cap savings nor better current memory."""
    if target not in TARGETS:
        raise ValueError('Unregistered private depth.')
    p = ctx.project_start(prior, sample)
    ram, vram = p['projected_ram_mib'], p['projected_vram_mib']
    # Debit estimated full growth from the same 8K mapping; always charge extra
    # host overhead before startup. When deferring KV, attest baseline mapping
    # and gate the entire remaining allocation at READY instead.
    growth = (target - INITIAL) * KV_UPPER_BYTES // (1024**2)
    if not number(ram) or not number(vram) or ram < ctx.RAM + HOST_OVERHEAD or vram < ctx.VRAM:
        raise RuntimeError('Projected 16K peak plus additional startup overhead does not fit.')
    full = ram >= ctx.RAM + HOST_OVERHEAD + growth + SCRATCH and vram >= ctx.VRAM + growth + SCRATCH
    return dict(p, projected_full_kv=full, host_overhead_mib=HOST_OVERHEAD,
                full_kv_and_scratch_per_pool_mib=growth + SCRATCH)


def placement(kv, worker, raw, target, prior):
    """Prove reduced physical placement and plausible full VMM map from native logs."""
    slabs, chunks, disk, gpu = kv.geometry(raw, worker.info)
    stock, stock_chunks, stock_disk, stock_gpu = prior['geometry']
    if ([(b, n) for b, _, n in slabs] != [(b, n) for b, _, n in stock]
            or sum(g for _, g, _ in slabs) != gpu or not 0 < gpu <= stock_gpu
            or sum(b*g for b, g, _ in slabs) > 8*GIB
            or not 0 < chunks[0] <= min(4096, stock_chunks[0]) or chunks[1] != stock_chunks[1]
            or not stock_disk <= disk <= 10240-gpu):
        raise ValueError('Expert placement differs from the registered reduction envelope.')
    maps = kv.KV.findall(raw)
    if len(maps) != 1 or len(maps[0]) != 2 or any(len(field) > 8 for field in maps[0]):
        raise ValueError('Missing unique native VMM geometry.')
    mapped, total = map(float, maps[0])
    growth = (target - INITIAL) * KV_UPPER_BYTES / GIB
    if (mapped != .12 or not mapped < total or total + .005 < target * KV_BYTES / GIB
            or total - .005 > .125 + growth):
        raise ValueError('Implausible full map or startup mapping is not the calibrated 8K mapping.')
    argv = list(worker.process.args)
    base = list(prior['argv'])
    i = base.index('--max-ctx')
    if base.count('--max-ctx') != 1 or base[i+1] != '16384' or argv.count('--vram-budget') != 1:
        raise ValueError('Ambiguous native launch arguments.')
    base[i+1] = str(target)
    j = argv.index('--vram-budget')
    if argv[j:j+2] != ['--vram-budget', VRAM_CAP] or argv[:j]+argv[j+2:] != base:
        raise ValueError('Native launch differs from calibrated arguments plus context and reduced cap.')
    if worker.ready.split()[:2] != ['READY',str(target)]:
        raise ValueError('Native READY did not confirm requested context.')
    return dict(mapped_gib=mapped, total_gib=total, card_chunks=chunks[0], total_chunks=chunks[1],
                ssd_experts=disk, vram_experts=gpu, vram_slab_bytes=sum(b*g for b,g,_ in slabs),
                remaining_kv_per_pool_mib=math.ceil((total-mapped+.01)*1024),
                slabs=slabs)


def ready_budget(ctx, observed, native):
    ctx.require_memory(observed)
    charge = native['remaining_kv_per_pool_mib'] + SCRATCH
    if observed['ram_mib'] < ctx.RAM + charge or observed['vram_mib'] < ctx.VRAM + charge:
        raise RuntimeError('Observed READY memory does not cover remaining KV in both pools plus scratch.')
    return charge


def fixture_bounds(prompt, fixture, target):
    text, expected, count, positions = fixture
    if (not isinstance(text, str) or not isinstance(expected, str) or not expected
            or type(count) is not int or (count!=80000 if target==81920 else count<target-1024) or count > target-CAP-32
            or len(prompt.ids(text, thinking=False)) != count or not isinstance(positions,dict)
            or set(positions) != {'A','B','C'}
            or any(type(positions[k]) is not int or abs(positions[k]/count-d) > .05
                   for k,d in zip('ABC',(.1,.5,.9)))):
        raise ValueError('Fixture is not a near-limit three-depth exact workload.')
    return text, expected, count, positions


def observation(ctx, rate_bounds, result, expected, count):
    # Preserve real token counts/rates even if correctness fails; do not emit text.
    row = {k:result.get(k) for k in ('prompt_ids','prompt_actual','completion','reused','decode_ms','prefill_ms',
                                      'decode_tps','prefill_tps','first_token_s','wall_s')}
    for key in ('prompt_ids','prompt_actual','completion','reused'):
        if type(row[key]) is not int or not number(row[key],upper=max(TARGETS)):
            raise ValueError('Malformed native token accounting.')
    for key in set(row)-{'prompt_ids','prompt_actual','completion','reused'}:
        if row[key] is not None and not number(row[key]):
            raise ValueError('Malformed native timing.')
    if row['reused'] > row['prompt_actual'] or row['completion'] > CAP:
        raise ValueError('Native counters exceed the frozen request envelope.')
    text, finish = result['text'], result['finish']
    exact, sustained = text == expected, 100 < row['completion'] <= CAP
    fresh_ok = row['prompt_ids'] == row['prompt_actual'] == count and row['reused'] == 0
    radii = rate_bounds(dict(row,actual_output=row['completion'])) if sustained else None
    passed = exact and sustained and fresh_ok and radii is not None and finish in ('stop','eos')
    import re
    seals=re.findall(r'SEAL-[0-9A-F]{12}',expected.partition('\n\n')[0]); found=[text.count(s)==1 for s in seals]
    return dict(row, seals_recalled=found, seals_in_order=len(seals)==3 and all(found) and [text.index(s) for s in seals]==sorted(text.index(s) for s in seals), notice_exact=text.endswith(expected.partition('\n\n')[2]) if '\n\n' in expected else None,
                actual_input=row['prompt_actual'], fresh_input=row['prompt_actual']-row['reused'],
                actual_output=row['completion'], answer_sha256=ctx.sha(text.encode()), correct=exact,
                fresh_input_verified=fresh_ok, sustained=sustained, rate_consistent=radii is not None,
                finish=finish if finish in ('stop','eos','length') else 'other', passed_fixture=passed)


def run(target):
    from importlib.metadata import version
    import balanced_kv_trial as kv
    from balanced_warm_trial import rate_bounds
    from compare_stock_tiers import final_ssd_report
    from depth_fixture import make_fixture

    ctx = kv.ctx
    if Path(sys.executable).resolve() != ctx.BASE or (version('tokenizers'),version('jinja2')) != ('0.22.1','3.1.6'):
        raise ValueError('Use staged base Python and tokenizer.')

    class DepthEngine(ctx.ContextEngine):
        private_context_trial = True
        private_depth_trial = True

    life = ctx.StackLifecycle(registry_path=ctx.HOST/'config/models.json', state_dir=ctx.HOST/'.runtime/local-stack',runtime_root=ctx.HOST)
    ctx.require_stopped(life.status())
    source, conditions, digests = ctx.load_source(ctx.SOURCE,'Balanced',BUDGET)
    files = ctx.ArtifactSnapshot(ctx.paths()); host = ctx.host_facts(); hashes = files.hashes()
    ctx.verify_pins(conditions,hashes,host,'Balanced')
    prompt = ctx.VerbatimPrompt()
    prior = kv.calibration(prompt,host,hashes,source,digests)
    if prior['journal_sha256'] != CAL_SHA256:
        raise ValueError('Closed 16K baseline is not the pinned receipt.')
    text, expected, count, positions = fixture_bounds(prompt,make_fixture(prompt,target),target)
    prestart(ctx,prior,ctx.sample(),target)
    folder = ctx.OUT/('private-depth-'+uuid.uuid4().hex); folder.mkdir()
    log = folder/f'engine-{target}-512-0.stderr.log'
    print(folder,flush=True)
    started = time.monotonic()
    with (folder/'stages.jsonl').open('x',encoding='utf-8') as journal:
        def emit(stage, **fields):
            ctx.append_event(journal, stage=stage, elapsed_s=time.monotonic()-started, **fields)
        def stable():
            files.check()
            if ctx.paths()!=files.paths or ctx.host_facts()!=host:
                raise RuntimeError('Host or pinned artifact inventory changed.')
        def reserved(observed):
            prestart(ctx,prior,observed,target)
            stable()
            sample=ctx.sample()
            emit('reserved',sample=sample,projection=prestart(ctx,prior,sample,target))
        emit('start', target=target, ram_budget_mib=BUDGET, vram_expert_cap_gib=VRAM_CAP,
             timeout_s=DEADLINES[target], baseline_sha256=CAL_SHA256, host=host, sha256=hashes,
             target_input_tokens=count, positions=positions, prompt_sha256=ctx.sha(text.encode()),
             expected_sha256=ctx.sha(expected.encode()))
        try:
            with DepthEngine(folder,prompt,target,512,False,tier='Balanced',notice_ring_slots=256,
                             notice_preflight=reserved,stress_budget_mib=BUDGET,
                             stress_deadline=started+DEADLINES[target]) as worker:
                stable()
                native = placement(kv,worker,ctx.bounded_read(log),target,prior)
                sampled = ctx.sample()
                charge = ready_budget(ctx,sampled,native)
                emit('ready',instance=worker.instance_id,sample=sampled,additional_mib_per_pool=charge,**native)
                ready_budget(ctx,ctx.sample(),native)
                outcome = observation(ctx,rate_bounds,worker.infer(text,cap=CAP,timeout=DEADLINES[target]),expected,count)
                emit('observed',**outcome)
            stable()
            raw = ctx.bounded_read(log)
            samples, ram, vram, fault = worker.guard.summary()
            ssd = final_ssd_report(log)
            if (worker.process.poll()!=0 or type(samples) is not int or samples<=0 or fault is not None
                    or not number(ram,ctx.RAM) or not number(vram,ctx.VRAM) or not ssd
                    or placement(kv,worker,raw,target,prior)!=native):
                raise RuntimeError('Guard, placement or closure did not verify.')
            ctx.require_stopped(life.status())
            emit('closed',guard_samples=samples,min_ram_mib=ram,min_vram_mib=vram,ssd=ssd,
                 stderr_sha256=ctx.sha(raw),passed_fixture=outcome['passed_fixture'],serving_change=False)
        except BaseException as exc:
            emit('refused',error_type=type(exc).__name__)
            raise
    return 0 if outcome['passed_fixture'] else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true',help='Explicitly run one private cold depth trial.')
    parser.add_argument('--target',type=int,choices=TARGETS,required=False)
    args = parser.parse_args()
    if args.run:
        if args.target is None:
            parser.error('--run requires --target')
        try:
            return run(args.target)
        except Exception as exc:
            parser.exit(1,f'Depth trial refused ({type(exc).__name__}); no retry. Inspect sanitized stages.\n')
    print(json.dumps(dict(mode='offline plan', targets=TARGETS, selected=args.target, output_cap=CAP,
                          ram_budget_mib=BUDGET, vram_expert_cap_gib=VRAM_CAP, no_serving_change=True)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

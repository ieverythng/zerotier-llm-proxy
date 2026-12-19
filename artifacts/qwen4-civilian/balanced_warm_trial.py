"""Private Balanced calibration and matched cold A/B; not a promotion or deployment."""

import argparse
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import re
import stat
import struct
import time

from bench import Engine
from compare_notice_budget import _BACKOFF, _PLACEMENT, append_event, bounded_read, number
from compare_ring_at_boundary import CONDITIONS, gpu_count, load_source, project_start, verify_pins
from compare_stock_tiers import (
    ArtifactSnapshot, DATA, ENGINE, HOST, OUT, PLE, Prompt, StackLifecycle,
    final_ssd_report, host_facts, require_memory, require_stopped, sample,
)
from local_stack.civilian_tier_trial import _checkpoint, _reduce

TIER, BUDGET, SLOTS = 'Balanced', 4608, 256
TARGET_TPS = 20
CALIBRATION = (
    'Explain how to tune a guitar by ear, then describe its major parts and what they do. Write about 180 words.',
    'Compare a mechanical clock, a paper calendar, and an hourglass. Write about 180 words.',
    'Describe the properties of clay, glass, and copper for a general museum audience. Write about 180 words.',
    'Summarize how a seed sprouts, a leaf uses sunlight, and a fruit develops. Write about 180 words.',
)
_NOTICE = (
    'The neighborhood repair cafe will meet in the community hall on Saturday morning. Bring one small item '
    'and write your name on a paper tag. A volunteer at the entrance will show you where to wait. '
    'The room beside the kitchen is for clothes and soft toys. The tables near the windows are for bicycles '
    'and hand tools. If your item uses a battery, remove it before handing the item to a helper. '
    'Keep small screws and fittings together in a bag. Tea will be served at eleven, and the last repair '
    'will begin at noon. If the team cannot finish your item, take it home with the tag still attached.'
)
_HOLDOUT = (
    'At low tide, the keeper walks the length of the stone pier and checks each wooden marker. In the first '
    'section, seaweed collects between the steps, so the keeper lifts it into a wide basket. In the next '
    'section, crabs hide beneath the boards and are left undisturbed. At the far end, the flag is lowered '
    'and the short ladder is pulled out of the water. A card in the shelter records the time of the visit, '
    'the direction of the wind, and the names of the two people on duty. Visitors are asked to stand behind '
    'the painted line while the work is in progress. When the tide turns, the keeper carries the basket '
    'back to the storehouse, hangs the flag by the door, and leaves the card on the desk for the next '
    'watch. On a clear evening, the volunteers close the shelter only after the last boat has returned.'
)
CASES = tuple((name, 'Copy the following passage exactly. Output only the passage.\n\n'+text, text)
              for name,text in (('notice',_NOTICE),('holdout',_HOLDOUT)))


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fixture_ids():
    return [(name, sha(prompt.encode()), sha(expected.encode())) for name,prompt,expected in CASES]


def private_profile(directory, path):
    directory = Path(directory).resolve(strict=True)
    if path is None:
        return 'off'
    path = Path(path)
    if (not path.is_absolute() or path.parent.resolve(strict=True) != directory
            or path.name != 'routing.usage' or path.is_symlink() or path.resolve().parent != directory):
        raise ValueError('Profile must be the fixed absolute file in this fresh trial directory.')
    return str(path)


class BalancedEngine(Engine):
    def __init__(self, directory, prompt, *, profile, preflight):
        self._profile_arg = private_profile(directory, profile)
        super().__init__(directory,prompt,8192,512,False,tier=TIER,stress_budget_mib=BUDGET,
                         notice_ring_slots=SLOTS,notice_preflight=preflight,stress_deadline=time.monotonic()+1160)

    def usage_profile_arg(self):
        return self._profile_arg


# This exact diagnostic format is embedded in the pinned engine binary.
_USAGE_START = re.compile(rb'^q4lite tier: the placement starts from the usage profile (.+) \((\d{1,12}) tokens\)\r?$', re.MULTILINE)
_SLABS = re.compile(rb'^q4lite tier: slab size classes \(bytes: on the card / all\): (.+)\r?$', re.MULTILINE)


def slab_geometry(log):
    groups = _SLABS.findall(log)
    if len(groups) != 1:
        raise ValueError('Missing source expert geometry.')
    entries = [re.fullmatch(rb'(\d+): (\d+) / (\d+)', item.strip()) for item in groups[0].strip().rstrip(b';').split(b';')]
    if not all(entries):
        raise ValueError('Malformed source expert geometry.')
    sizes = [tuple(map(int, item.groups())) for item in entries]
    if (sum(count for _,_,count in sizes)!=10240 or len({size for size,_,_ in sizes})!=len(sizes)
            or any(size<=0 or not 0<=gpu<=count or count<=0 for size,gpu,count in sizes)):
        raise ValueError('Source expert geometry does not describe the pinned pack.')
    return sorted(sizes)


def expert_bytes(log):
    return sum(size*count for size,_,count in slab_geometry(log))


def startup_chunks(log):
    chunks = re.findall(rb'^tier: (\d+) of (\d+) chunks of experts on the card .*?SSD tier: 0 layer calls,',log,re.MULTILINE)
    if len(chunks)!=1:
        raise ValueError('Missing unique startup GPU chunk allocation.')
    current,total=map(int,chunks[0])
    if not 0<current<=total:
        raise ValueError('Invalid native chunk allocation.')
    return current,total


def bind_capacity(log, counts, source, arm):
    # Chunk capacity is fixed; a learned ordering is allowed to change how many
    # variable-size slabs fit. A stock control must reproduce the selected rung.
    geometry = slab_geometry(log)
    if startup_chunks(log)!=source['chunks']:
        raise ValueError('Native GPU chunk capacity differs from the selected source.')
    if ([(s,n) for s,_,n in geometry] != [(s,n) for s,_,n in source['slabs']]
            or sum(g for _,g,_ in geometry)!=counts['vram_experts']):
        raise ValueError('Native slab geometry and GPU count do not match the evidence.')
    if arm!='warm' and (geometry!=source['slabs'] or counts['ssd_experts']!=source['effective_ssd_experts']):
        raise ValueError('Stock placement differs from the selected source.')
    return dict(vram_body_bytes=sum(s*g for s,g,_ in geometry),card_chunks=source['chunks'][0],
                total_expert_chunks=source['chunks'][1],slab_classes=geometry)


def profile_mass(raw, expected_bytes):
    if len(raw)!=24+4*10240:
        raise ValueError('Invalid native usage profile size.')
    magic,version,n,total,tokens = struct.unpack_from('<IIIQf',raw)
    if (magic,version,n,total)!=(0x53553451,1,10240,expected_bytes) or not math.isfinite(tokens) or tokens<256:
        raise ValueError('Native usage profile does not bind to stock Balanced or has too few tracked tokens.')
    if any(not math.isfinite(value) or value<0 for (value,) in struct.iter_unpack('<f',raw[24:])):
        raise ValueError('Invalid usage histogram weights.')
    return tokens


def profile_attestation(log, arm, profile, expected_mass=None):
    hits = _USAGE_START.findall(log)
    if arm != 'warm':
        if hits or b'ranked by STRP profile' not in log:
            raise ValueError('Expected the built-in stock order, without a persisted profile.')
        return None
    if len(hits)!=1:
        raise ValueError('No unambiguous persisted-order native startup receipt.')
    parsed_path,tokens = hits[0]
    if parsed_path.decode('utf-8')!=str(profile) or int(tokens)<256 or abs(int(tokens)-expected_mass)>0.5:
        raise ValueError('Native startup did not use this private clone with >=256 tracked tokens.')
    return int(tokens)


def profile_at_close(log, arm, profile, frozen, total):
    tracked = profile_attestation(log,arm,profile,profile_mass(frozen,total) if arm=='warm' else None)
    if arm=='stock':
        return {'mode':'off'}
    if profile.is_symlink():
        raise ValueError('Profile ownership changed.')
    actual = bounded_read(profile)
    if arm=='warm' and actual!=frozen:
        raise ValueError('Native evaluation modified the private clone; no result qualifies.')
    mass = profile_mass(actual,total)
    return dict(mode='calibration-only' if arm=='calibrate' else 'frozen-clone',
                sha256=sha(actual),native_tracked_tokens=tracked,profile_token_mass=mass)


def placement(log, info):
    hits = _PLACEMENT.findall(log)
    gpu = gpu_count({'info': info})
    if len(hits)!=1 or _BACKOFF.search(log):
        raise ValueError('Native placement evidence absent, ambiguous, or backed off.')
    experts,budget,slots = map(int,hits[0])
    if budget!=BUDGET or slots!=SLOTS or not 0 < experts <= 10240-gpu:
        raise ValueError('Native budget, ring, or expert counts are invalid.')
    return dict(ssd_experts=experts,vram_experts=gpu,ram_experts=10240-gpu-experts,ring_slots=slots,budget_mib=budget)


def infer(worker, text):
    process, guard = worker.process, worker.guard
    before = _checkpoint(worker,sample,process,guard)
    result = worker.infer(text,cap=256,timeout=180,thinking=False)
    after = _checkpoint(worker,sample,process,guard)
    if (not isinstance(result,dict) or result.get('finish') not in ('stop','eos','length')
            or result.get('prompt_ids') != len(worker.prompt.ids(text,thinking=False))):
        raise RuntimeError('Native result did not settle with pinned text tokenization.')
    return result,before,after


class VerbatimPrompt(Prompt):
    def text(self, ids):
        # Do not silently turn an extra newline/space into a byte-exact hit.
        return self.tokenizer.decode(ids, skip_special_tokens=True)


def rate_bounds(row):
    """Intersect STAT's .01 tok/s interval with DONE's .1 ms interval (q4_serve.hpp:518–520)."""
    made,ms,shown = row['actual_output'],row.get('decode_ms'),row.get('decode_tps')
    if (type(made) is not int or not 100 <= made <= 256 or not number(ms,minimum=0.1)
            or not number(shown,minimum=1e-9)):
        return None
    steps = 1000*(made-1)  # first emitted token was produced by prefill
    lower,upper = max(shown-.005,steps/(ms+.05)),min(shown+.005,steps/(ms-.05))
    return (lower,upper) if lower<=upper else None


def compare(stock, warm):
    expected = [n for n,_,_ in CASES]
    if any([r['case'] for r in rows] != expected for rows in (stock,warm)):
        raise ValueError('Require both fixed evaluation cases in each arm.')
    rows = []
    for a,b,(_,prompt_sha,expected_sha) in zip(stock,warm,fixture_ids()):
        slow,fast = rate_bounds(a),rate_bounds(b)
        exact = all(r['correct'] is True and r['answer_sha256']==r['expected_sha256']==expected_sha
                    and r['prompt_sha256']==prompt_sha and r['finish']=='stop' and r['reused_input']==0
                    and 0 < r['fresh_input']==r['actual_input']==r['template_input'] for r in (a,b))
        matched = bool(exact and slow and fast and a['actual_output']==b['actual_output'] and a['fresh_input']==b['fresh_input'])
        rows.append(dict(case=a['case'],matched=matched,stock_exact=a['correct'],warm_exact=b['correct'],
                         stock_decode_tps=a['decode_tps'],warm_decode_tps=b['decode_tps'],
                         target_verified=bool(matched and fast[0]>=TARGET_TPS and fast[0]>slow[1]),
                         delta_decode_tps=b['decode_tps']-a['decode_tps'] if matched else None))
    candidate = all(r['target_verified'] for r in rows)
    return dict(comparisons=rows,target_decode_tps=TARGET_TPS,candidate=candidate,promoted=False,
                independent_validation_required=True)


def run_trial(out, source, *, prompt, life, files, host, total):
    seen = {source['instance_id']}
    receipts = {}
    with (out/'warm-trial.jsonl').open('x',encoding='utf-8',newline='\n') as journal:
        frozen = None
        last_close = source['closed_at']
        for arm in ('calibrate','stock','warm'):
            folder = out/arm
            folder.mkdir()
            profile = (folder/'routing.usage').resolve() if arm != 'stock' else None
            if profile is not None and arm=='warm':
                with profile.open('xb') as clone:
                    clone.write(frozen)
                profile.chmod(stat.S_IREAD)
                # Native save opens this sibling as a file before replacing the profile.
                profile.with_name(profile.name+'.tmp').mkdir()
            logpath = folder/'engine-8192-512-0.stderr.log'
            rows = []

            def preflight(observed):
                projected = project_start(source,observed)
                if observed['at'] < last_close:
                    raise RuntimeError('Startup snapshot predates earlier closure.')
                files.check()
                if host_facts()!=host:
                    raise RuntimeError('Host identity changed under reservation.')
                if arm=='warm' and bounded_read(profile)!=frozen:
                    raise RuntimeError('Private candidate clone differs from frozen calibration.')
                append_event(journal,stage='admitted',arm=arm,start=observed,**projected)
            try:
                require_stopped(life.status())
                project_start(source,sample())
                start=time.monotonic()
                with BalancedEngine(folder,prompt,profile=profile,preflight=preflight) as worker:
                    if worker.instance_id in seen:
                        raise ValueError('An instance was reused.')
                    seen.add(worker.instance_id)
                    initial = bounded_read(logpath)
                    counts = placement(initial,worker.info)
                    tracked = profile_attestation(initial,arm,profile,profile_mass(frozen,total) if arm=='warm' else None)
                    append_event(journal,stage='ready',arm=arm,instance=worker.instance_id,
                                 readiness_s=time.monotonic()-start,native_loaded_tokens=tracked,**counts,
                                 **bind_capacity(initial,counts,source,arm))
                    if arm=='calibrate':
                        for index,text in enumerate(CALIBRATION):
                            result,_,_=infer(worker,text)
                            append_event(journal,stage='calibration_case',arm=arm,index=index,
                                         prompt_sha256=sha(text.encode()),actual_input=result['prompt_actual'],
                                         output=result['completion'])
                    else:
                        for name,text,expected in CASES:
                            result,before,after=infer(worker,text)
                            row=dict(_reduce(name,text,expected,result,8192,before,after),
                                     template_input=result['prompt_ids'],finish=result['finish'])
                            rows.append(row)
                            append_event(journal,stage='case',arm=arm,observation=row)
                if worker.process.poll()!=0:
                    raise RuntimeError('Native process did not close cleanly.')
                require_stopped(life.status()); require_memory(sample()); files.check()
                if host_facts()!=host:
                    raise RuntimeError('Host identity changed at closure.')
                n,ram,vram,fault=worker.guard.summary()
                if (fault or not number(n,integer=True,minimum=1) or not number(ram,minimum=1792)
                        or not number(vram,minimum=1024)):
                    raise RuntimeError('Physical watchdog or measured cushion failed.')
                log=bounded_read(logpath)
                if placement(log,worker.info)!=counts or (ssd:=final_ssd_report(logpath)) is None:
                    raise RuntimeError('Final native placement or SSD totals are unverified.')
                profile_evidence=profile_at_close(log,arm,profile,frozen,total)
                if arm=='calibrate':
                    frozen=bounded_read(profile)
                    with (out/'frozen-calibration.usage').open('xb') as receipt:
                        receipt.write(frozen)
                receipts[arm]=rows
                last_close=time.time()
                append_event(journal,stage='closed',arm=arm,closed_at=last_close,guard_samples=n,min_ram_mib=ram,
                             min_vram_mib=vram,final_ssd=ssd,stderr_sha256=sha(log),profile=profile_evidence)
            except BaseException as exc:
                append_event(journal,stage='stopped',arm=arm,error_type=type(exc).__name__)
                raise
        result=compare(receipts['stock'],receipts['warm'])
        append_event(journal,stage='verdict',**result)
        return result


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--confirmed-private-balanced-warm',action='store_true',required=True)
    cli.add_argument('--source-dir',type=Path,required=True)
    args=cli.parse_args()
    if not callable(getattr(Engine,'usage_profile_arg',None)):
        cli.error('The pinned runner has no usage-profile hook.')
    folder=args.source_dir.resolve(strict=True)
    if folder.parent!=OUT.resolve():
        cli.error('Choose one ladder receipt directly below the benchmark directory.')
    source,conditions,digests=load_source(folder,TIER,BUDGET)
    baseline_log=bounded_read(folder/'balanced-4608'/TIER/'engine-8192-512-0.stderr.log')
    if sha(baseline_log)!=source['source_sha256']['stderr']:
        raise ValueError('Source expert geometry does not match the closed receipt.')
    total=expert_bytes(baseline_log)
    source=dict(source,slabs=slab_geometry(baseline_log),chunks=startup_chunks(baseline_log))
    life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    require_stopped(life.status()); project_start(source,sample())
    host=host_facts(); root=Path(__file__).resolve().parents[2]
    paths={TIER: DATA/'Qwen4-35B-A3B-Balanced.strata','engine':ENGINE,'ple':PLE,
           'tokenizer':DATA/'tokenizer/tokenizer.json','template':DATA/'tokenizer/chat_template.jinja',
           'build':ENGINE.parent/'BUILD.json','workload':root/'local_stack/civilian_tier_trial.py',
           'admission':root/'local_stack/civilian_admission.py','bench':OUT/'bench.py',
           'driver':Path(__file__).resolve(),'ring_helper':OUT/'compare_ring_at_boundary.py',
           'source_helper':OUT/'compare_notice_budget.py'}
    paths.update({p.name:p for p in ENGINE.parent.glob('*.dll')})
    if any(not path.is_absolute() for path in paths.values()):
        raise ValueError('All pinned artifacts must be absolute.')
    files=ArtifactSnapshot(paths); hashes=files.hashes(); verify_pins(conditions,hashes,host,TIER)
    out=OUT/datetime.now(timezone.utc).strftime('balanced-warm-%Y%m%d-%H%M%SZ'); out.mkdir()
    with (out/'conditions.jsonl').open('x',encoding='utf-8',newline='\n') as manifest:
        append_event(manifest,source=folder.name,source_hashes=digests,source_native=source['source_sha256'],host=host,
                     sha256=hashes,conditions=dict(CONDITIONS,budget_mib=BUDGET,workload='balanced-private-warm-v1'),
                     calibration_hashes=[sha(s.encode()) for s in CALIBRATION],fixtures=fixture_ids())
    print(run_trial(out,source,prompt=VerbatimPrompt(),life=life,files=files,host=host,total=total),flush=True)


if __name__=='__main__':
    main()

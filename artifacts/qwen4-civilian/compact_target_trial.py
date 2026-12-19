"""One private stock Compact 150K diagnostic; default is offline planning."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import sys
import threading
import time
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parent))
TARGET, INPUT, CAP = 150528, 150000, 256
SECONDS, SCRATCH = 600, 256
RAM_FLOOR, VRAM_FLOOR = 2048, 896
KV_BYTES, GIB = 10560, 1024**3
BASELINE = 'run-20261205-215629Z'
PROVENANCE = 'tier-run-20261206-043802Z/conditions.json'
PINS = {
    f'{BASELINE}/observations.jsonl': 'c14a0e0e2da17a47b89b2707b1353b1f5555a120944e8d3aa343d9bb39c14061',
    f'{BASELINE}/engine-100352-512-0.stderr.log': '7cae44f4df456d1b25483c0db9ab6292ab05126c12ca30ddbab629782cdfd1c6',
    f'{BASELINE}/restoration-verified.json': '4c770a3d1d77021f206d812bdfb893fd91092def3efe59da67ec99abe809d269',
    PROVENANCE: '444362d2f9ec20fa8d346120cc13e3457f5571338dc2e7333dfc06234e3300c1',
}
KV = re.compile(rb'^kv: (\d{1,2}\.\d\d) of (\d{1,2}\.\d\d) GiB mapped under 40 pools ', re.M)
CHUNKS = re.compile(rb'^tier: (\d+) of (\d+) chunks of experts on the card .*?, (\d+) chunks given to the KV, (\d+) taken back', re.M)
GROWTH = re.compile(rb'^q4lite elastic: KV grows to (\d+) cells \((\d+) chunks from free card memory, (\d+) taken from the experts\)', re.M)
NO_DISK = b'drive reads of experts: 0 (every expert was in VRAM or pinned RAM)'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read_pins(directory):
    blobs = {}
    for name, digest in PINS.items():
        with (directory/name).open('rb') as handle:
            raw = handle.read(1024**2 + 1)
        if len(raw) > 1024**2 or sha(raw) != digest:
            raise ValueError('Historical Compact provenance changed.')
        blobs[name] = raw
    rows = [json.loads(line) for line in blobs[f'{BASELINE}/observations.jsonl'].splitlines()]
    result, recall, closure = rows[-3:]
    identity = dict(context=100352, chunk=512, vision=False)
    q = result['q']; log = blobs[f'{BASELINE}/engine-100352-512-0.stderr.log']
    restored = json.loads(blobs[f'{BASELINE}/restoration-verified.json'])
    if (len(rows)!=70 or result['kind']!='response' or result['id']!='perf-95500-c512-v0'
            or any(row[k]!=v for row in (result,closure) for k,v in identity.items())
            or (q['prompt_ids'],q['prompt_actual'],q['reused'],q['completion'])!=(95557,95557,0,256)
            or recall.get('id')!=result['id'] or recall.get('exact_prefix') is not True
            or closure['kind']!='resources' or closure['guard'] is not None or closure['samples']<=0
            or not restored['verified'] or NO_DISK not in log or KV.findall(log)!=[(b'0.12',b'1.02')]):
        raise ValueError('Historical Compact receipt did not close or is not comparable.')
    return json.loads(blobs[PROVENANCE]), log, closure


def memory_gate(require_memory, sample, *, native=None):
    if native is None:
        require_memory(sample,startup=True)
        # The old run has no comparable cold start sample. Do not treat its
        # shared-stack snapshot or reclaimed expert chunks as an admission lease.
        extra = math.ceil((TARGET-100352)*16/1024) + SCRATCH
        if sample['ram_mib'] < 3500+extra or sample['vram_mib'] < 12500+extra:
            raise RuntimeError('Insufficient cold headroom above the canonical startup floors.')
        return extra
    require_memory(sample)
    remaining = native['remaining_per_pool_mib'] + SCRATCH
    if sample['ram_mib'] < RAM_FLOOR+remaining or sample['vram_mib'] < VRAM_FLOOR+remaining:
        raise RuntimeError('READY physical headroom cannot cover remaining elastic KV plus scratch.')
    return remaining


def native_geometry(raw, reference, slabs):
    maps = KV.findall(raw)
    if len(maps)!=1 or maps[0][0]!=b'0.12':
        raise ValueError('Unexpected initial elastic mapping.')
    mapped,total = map(float,maps[0])
    nominal=TARGET*KV_BYTES/GIB
    if not nominal-.005 <= total <= nominal+.07:
        raise ValueError('Implausible full-context KV geometry.')
    old,new = slabs(reference),slabs(raw)
    chunks = CHUNKS.findall(raw)
    baseline = CHUNKS.findall(reference)
    if (new!=old or sum(g for _,g,_ in new)!=10240 or not baseline or not chunks or chunks[0]!=baseline[0]
            or re.search(rb'could not pin|pinning .* failed|RAM tier shrinks|stay in the model file',raw,re.I)):
        raise ValueError('Stock placement at READY differs from the verified Compact baseline.')
    if b'model Qwen4-35B-A3B-Compact tier compact format strata_v1.2 geometry q4_lite,' not in raw or b'PLE table IQ4_NL: 160003086 rows' not in raw:
        raise ValueError('Compact pack or PLE readiness mismatch.')
    card,total_chunks,given,back = map(int,chunks[0])
    if (card,total_chunks,given,back)!=(4095,4095,0,0):
        raise ValueError('Unexpected initial expert capacity.')
    return dict(mapped_gib=mapped,total_gib=total,card_chunks=card,
                remaining_per_pool_mib=math.ceil((total-mapped+.01)*1024))


def score_result(rate_bounds, data, expected, count):
    p, actual, reused, n = (data[k] for k in ('prompt_ids','prompt_actual','reused','completion'))
    if (any(type(v) is not int for v in (p,actual,reused,n)) or not 0 <= reused <= actual <= TARGET
            or not 0 < p <= TARGET or not 0 <= n <= CAP):
        raise ValueError('Malformed native token accounting.')
    fields = {k:data.get(k) for k in ('decode_ms','prefill_ms','decode_tps','prefill_tps','first_token_s','wall_s')}
    if any(v is not None and (type(v) not in (int,float) or not 0 <= v <= 10**12) for v in fields.values()):
        raise ValueError('Malformed native timing.')
    text, finish = data['text'], data.get('finish')
    exact, sustained = text == expected, n > 100
    fresh = p == actual == count and reused == 0
    rates_match = sustained and rate_bounds(dict(fields,actual_output=n)) is not None
    return dict(fields,template_input=p,actual_input=actual,fresh_input=actual-reused,actual_output=n,reused=reused,
                answer_sha256=sha(text.encode()),correct=exact,fresh_input_verified=fresh,sustained=sustained,
                rate_consistent=rates_match,finish=finish if finish in ('stop','eos','length') else 'other',
                passed_fixture=exact and fresh and rates_match and finish in ('stop','eos'))


def launch_arguments(bench):
    return [str(bench.ENGINE.resolve()),'--serve','--model',str(bench.PACK),'--ple-gguf',str(bench.PLE),
            '--device','0','--max-ctx',str(TARGET),'--kv','int8','--chunk','512','--parallel','1',
            '--vram-reserve','2048','--ram-reserve-mib','3277','--ple-io','direct','--usage-profile','off']


def bounded_send(worker, command, deadline):
    """The normal Engine has a blocking pipe; use a bounded writer, never reuse on failure."""
    left = deadline-time.monotonic()
    if left<=0:
        worker._stress_write_failed=True
        raise TimeoutError('Compact pipe deadline.')
    result=Queue(maxsize=1)
    def write():
        try:
            worker.process.stdin.write(command)
            worker.process.stdin.flush()
        except Exception:
            result.put(False)
        else:
            result.put(True)
    threading.Thread(target=write,daemon=True).start()
    try:
        if not result.get(timeout=left):
            raise OSError('Compact pipe write failed.')
    except (Empty,OSError):
        worker._stress_write_failed=True
        raise TimeoutError('Compact pipe write did not finish.') from None


def run():
    from importlib.metadata import version
    import bench
    from balanced_console import BASE
    from balanced_warm_trial import VerbatimPrompt, rate_bounds, slab_geometry
    from compare_notice_budget import append_event, bounded_read
    from compare_stock_tiers import ArtifactSnapshot, PINS as ASSETS, host_facts, require_memory, require_stopped
    from depth_fixture import make_fixture

    if Path(sys.executable).resolve()!=BASE or (version('tokenizers'),version('jinja2'))!=('0.22.1','3.1.6'):
        raise ValueError('Use staged Python and tokenizer.')
    life=bench.StackLifecycle(registry_path=bench.HOST/'config/models.json',state_dir=bench.HOST/'.runtime/local-stack',runtime_root=bench.HOST)
    require_stopped(life.status())
    provenance, reference, historical=read_pins(bench.OUT)
    def artifacts():
        return dict(Compact=bench.PACK,engine=bench.ENGINE,ple=bench.PLE,build=bench.ENGINE.parent/'BUILD.json',
                    tokenizer=bench.DATA/'tokenizer/tokenizer.json',template=bench.DATA/'tokenizer/chat_template.jinja',
                    **{p.name:p for p in bench.ENGINE.parent.iterdir() if p.suffix.lower()=='.dll'})
    files=ArtifactSnapshot(artifacts()); hashes=files.hashes(); host=host_facts()
    pins=provenance['sha256']
    if (host!=provenance['host'] or {k for k in hashes if k.lower().endswith('.dll')} !=
            {k for k in pins if k.lower().endswith('.dll')} or any(h!=pins.get(k) for k,h in hashes.items())
            or any(hashes.get(k)!=ASSETS[k] for k in ('Compact','engine','ple','tokenizer','template'))):
        raise ValueError('Compact provenance differs from the registered host or binaries.')
    def stable():
        files.check()
        if artifacts()!=files.paths or host_facts()!=host:
            raise ValueError('Host or Compact artifacts drifted.')
    prompt=VerbatimPrompt()
    text,expected,count,positions=make_fixture(prompt,TARGET)
    if (type(count) is not int or abs(count-INPUT)>4 or len(prompt.ids(text,thinking=False))!=count
            or not isinstance(positions,dict) or set(positions)!=set('ABC') or
            any(type(positions[k]) is not int or abs(positions[k]/count-d)>.02 for k,d in zip('ABC',(.1,.5,.9)))):
        raise ValueError('Compact near-limit fixture does not match the registered bounds.')
    memory_gate(require_memory,bench.sample())
    folder=bench.OUT/('private-compact-target-'+uuid.uuid4().hex); folder.mkdir()
    print(folder,flush=True)
    log=folder/f'engine-{TARGET}-512-0.stderr.log'
    with (folder/'stages.jsonl').open('x',encoding='utf-8') as journal:
        stage='start'
        def emit(event,**fields): append_event(journal,stage=event,at=time.time(),**fields)
        class CompactEngine(bench.Engine):
            request_deadline=None
            def trial_environment(self):
                return {k:v for k,v in os.environ.items() if not k.upper().startswith('STRATA_')}
            def _start(self, job):
                # This runs inside the inherited canonical reservation, before spawn.
                stable()
                observed=bench.sample()
                extra=memory_gate(require_memory,observed)
                emit('reserved',sample=observed,extra_mib_per_pool=extra)
                return super()._start(job)
            def _send(self, command, deadline):
                if self.request_deadline is not None:
                    deadline=min(deadline,self.request_deadline)
                bounded_send(self,command,deadline)
            def _recv(self, deadline):
                return super()._recv(min(deadline,self.request_deadline) if self.request_deadline is not None else deadline)
        emit('start',target=TARGET,template_input=count,output_cap=CAP,positions=positions,
             prompt_sha256=sha(text.encode()),expected_sha256=sha(expected.encode()),sha256=hashes,
             provenance_sha256=PINS,host=host,historical_min_ram_mib=historical['min_ram_mib'],
             historical_min_vram_mib=historical['min_vram_mib'],request_timeout_s=SECONDS)
        try:
            stage='startup'
            with CompactEngine(folder,prompt,TARGET,512,False,tier='Compact') as engine:
                stage='ready'
                stable()
                if list(engine.process.args)!=launch_arguments(bench):
                    raise ValueError('Native argv did not match the stock Compact contract.')
                bench.require_stock_ready(engine.info,engine.ready,tier='Compact',context=TARGET,chunk=512,vision=False)
                native=native_geometry(bounded_read(log),reference,slab_geometry)
                sampled=bench.sample()
                debit=memory_gate(require_memory,sampled,native=native)
                emit('ready',instance=engine.instance_id,sample=sampled,required_extra_per_pool_mib=debit,**native)
                memory_gate(require_memory,bench.sample(),native=native)
                stage='inference'
                engine.request_deadline=time.monotonic()+SECONDS
                try:
                    data=engine.infer(text,cap=CAP,thinking=False,timeout=SECONDS)
                finally:
                    engine.request_deadline=None
                row=score_result(rate_bounds,data,expected,count)
                emit('observed',**row)
                stage='closure'
            stable()
            require_stopped(life.status())
            samples,ram,vram,fault=engine.guard.summary()
            raw=bounded_read(log)
            growth=[tuple(map(int,m)) for m in GROWTH.findall(raw)]
            if (engine.process.poll()!=0 or type(samples) is not int or samples<=0 or fault is not None
                    or not math.isfinite(ram) or not math.isfinite(vram) or ram<RAM_FLOOR or vram<VRAM_FLOOR
                    or native_geometry(raw,reference,slab_geometry)!=native or raw.splitlines().count(NO_DISK)!=1):
                raise RuntimeError('Compact shutdown, placement or physical reserve was not verified.')
            emit('closed',guard_samples=samples,min_ram_mib=ram,min_vram_mib=vram,stderr_sha256=sha(raw),
                 ssd_reads=0,elastic_growth_steps=len(growth),max_observed_kv_cells=max((x[0] for x in growth),default=0),
                 reported_expert_chunks_transferred=sum(x[2] for x in growth),
                 passed_fixture=row['passed_fixture'],serving_change=False)
        except BaseException as exc:
            emit('refused',phase=stage,error_type=type(exc).__name__)
            raise
    return 0 if row['passed_fixture'] else 2


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true',help='Explicitly run one private cold Compact target trial.')
    args=parser.parse_args()
    if not args.run:
        print(json.dumps(dict(mode='offline plan',allocation=TARGET,target_fresh=INPUT,cap=CAP,
                              request_timeout_s=SECONDS,ready_admission_required=True)))
        return 0
    try:
        return run()
    except Exception as exc:
        parser.exit(1,f'Compact trial refused ({type(exc).__name__}); no retry. Inspect sanitized stages if created.\n')


if __name__=='__main__':
    raise SystemExit(main())

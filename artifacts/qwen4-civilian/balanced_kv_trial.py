"""Private cold 16K KV initialization A/B. Dry plan unless explicitly confirmed."""
import argparse
import json
from pathlib import Path
import re
import sys
import time
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parent))
import balanced_context_trial as ctx
from balanced_warm_trial import CASES, rate_bounds
from compare_stock_tiers import final_ssd_report

ARMS = (8192,16384)
# Pinned native log rounds to .01 GiB; upper bound .205 minus lower bound .115 = 92.16 MiB.
FULL_DEBIT = 93
KV = re.compile(rb'^kv: ([\d.]+) of ([\d.]+) GiB mapped under 40 pools ',re.M)


def geometry(log, info):
    disk,backoff = ctx.placement(log,ctx.BUDGET)
    if backoff: raise ValueError('Pin backoff; calibration required.')
    ctx.profile_attestation(log,'stock',None)
    return (ctx.slab_geometry(log),ctx.startup_chunks(log),disk,ctx.gpu_count({'info':info}))


def calibration_folder():
    return ctx.private_run_directory('WATSON_BALANCED_KV_EVIDENCE', '00db163af8c563ca91bf4ee112f86f701bd050d7ccc2f7c50b12eb73cc0fba6f')


def calibration(prompt, host, hashes, source, digests):
    folder = calibration_folder()
    journal=ctx.bounded_read(folder/'stages.jsonl'); rows=list(map(json.loads,journal.splitlines()))
    if [r.get('stage') for r in rows]!=['start','reserved','ready','observed','closed']:
        raise ValueError('Required calibrated 16K trial has not closed successfully.')
    start,res,ready,obs,end=rows; raw=ctx.bounded_read(folder/'engine-16384-512-0.stderr.log')
    text,expected,n,depths=ctx.fixture(prompt.ids,start['nonce'])
    cold=ctx.reference_16k(source,host,hashes)
    g=geometry(raw,ready['info'])
    if (start['nonce'] != folder.name.removeprefix('private-context-') or start['context']!=16384 or start['budget_mib']!=2048
        or start['host']!=host or start['sha256']!=hashes or start['source_digests']!=digests or start['depths']!=depths
        or start['fixture_sha256']!=ctx.sha(text.encode()) or start['template_tokens']!=n or obs['correct'] is not True
        or obs['answer_sha256']!=ctx.sha(expected.encode()) or not ctx.score(obs|{'text':expected},expected,n)
        or end['passed_fixture'] is not True or end['guard_samples']<=0 or end['min_ram_mib']<ctx.RAM
        or end['min_vram_mib']<ctx.VRAM or end['closed_at']>time.time() or end['stderr_sha256']!=ctx.sha(raw)
        or g!=(cold['slabs'],cold['chunks'],cold['effective_ssd_experts'],cold['vram_experts'])
        or ready['ready'].split()[:2]!=['READY','16384'] or KV.findall(raw)!=[(b'0.12',b'0.20')]):
        raise ValueError('Historical calibrated 16K evidence mismatch.')
    return dict(start_snapshot=res['sample'],closed_at=end['closed_at'],min_ram_mib=end['min_ram_mib'],
                min_vram_mib=end['min_vram_mib'],geometry=g,argv=ready['argv'],journal_sha256=ctx.sha(journal))


def project(prior, observed, cells):
    if cells not in ARMS: raise ValueError('Unknown initialization arm.')
    p=ctx.project_start(prior,observed)
    debit=FULL_DEBIT if cells==16384 else 0
    if p['projected_ram_mib']-debit<ctx.RAM or p['projected_vram_mib']-debit<ctx.VRAM:
        raise RuntimeError('Not enough projected free physical memory for this arm.')
    return dict(p,additional_charge_per_pool_mib=debit)


def attest(w, raw, prior, cells):
    argv=list(w.process.args); pair=['--kv-init-cells',str(cells)]
    pos=argv.index(pair[0])
    if (argv.count(pair[0])!=1 or argv[pos:pos+2]!=pair or argv[:pos]+argv[pos+2:]!=prior['argv']
        or geometry(raw,w.info)!=prior['geometry'] or KV.findall(raw)!=[({8192:b'0.12',16384:b'0.20'}[cells],b'0.20')]):
        raise ValueError('Unmatched native argv, KV mapping or expert geometry. Separate cold calibration required.')


def workload(prompt, long):
    _,text,expected=CASES[0]
    if long:
        recall,seals,_,_=ctx.fixture(prompt.ids,'paired-kv-16k-v1')
        records=recall.rsplit('Return only',1)[0]
        text=(records+'\nOn the first line give the Amber, Birch and Cedar seals in that order, separated by single spaces. '
              'On the second line copy the following notice exactly. Output only these two lines.\n\n'+expected)
        expected=seals+'\n'+expected
    n=len(prompt.ids(text))
    if not ((14000<=n<=16384-288) if long else (100<=n<=512)):
        raise ValueError('Paired fixture outside registered fresh input range.')
    return text,expected,n


def measure(res,expected,n):
    if (res['text']!=expected or res['finish'] not in ('eos','stop') or res['reused']!=0 or
        not res['prompt_ids']==res['prompt_actual']==n or not 100<=res['completion']<=256):
        raise ValueError('Not an exact sustained matched observation.')
    row=dict(actual_output=res['completion'],**{k:v for k,v in res.items() if k!='text'})
    if not rate_bounds(row): raise ValueError('Decode counters inconsistent.')
    return row


def run(long=False):
    from importlib.metadata import version
    if Path(sys.executable).resolve()!=ctx.BASE or (version('tokenizers'),version('jinja2'))!=('0.22.1','3.1.6'):
        raise ValueError('Require staged Python and tokenizer.')
    life=ctx.StackLifecycle(registry_path=ctx.HOST/'config/models.json', state_dir=ctx.HOST/'.runtime/local-stack',runtime_root=ctx.HOST)
    ctx.require_stopped(life.status())
    source,conditions,digests=ctx.load_source(ctx.SOURCE,'Balanced',2048)
    files=ctx.ArtifactSnapshot(ctx.paths()); host=ctx.host_facts(); hashes=files.hashes()
    ctx.verify_pins(conditions,hashes,host,'Balanced'); prompt=ctx.VerbatimPrompt()
    prior=calibration(prompt,host,hashes,source,digests); text,expected,n=workload(prompt,long)
    out=ctx.OUT/('kv-ablation-'+uuid.uuid4().hex); out.mkdir(); print(out,flush=True)
    with (out/'pair.jsonl').open('x',encoding='utf-8') as journal:
        def emit(stage,**fields): ctx.append_event(journal,stage=stage,at=time.time(),**fields)
        emit('registered',arms=ARMS,sha256=hashes,host=host,calibration=prior['journal_sha256'],
             template_input=n,prompt_sha256=ctx.sha(text.encode()),answer_sha256=ctx.sha(expected.encode()),long=long)
        outcomes=[]
        for cells in ARMS:
            folder=out/str(cells); folder.mkdir(); started=time.monotonic()
            def reserved(observed):
                project(prior,observed,cells); files.check()
                if ctx.paths()!=files.paths or ctx.host_facts()!=host: raise RuntimeError('Host or binaries changed.')
                now=ctx.sample(); emit('reserved',cells=cells,sample=now,projection=project(prior,now,cells))
            try:
                ctx.require_stopped(life.status()); project(prior,ctx.sample(),cells)
                w=ctx.ContextEngine(folder,prompt,16384,512,False,tier='Balanced',notice_ring_slots=256,
                    notice_preflight=reserved,stress_budget_mib=2048,stress_deadline=started+1780)
                w.private_kv_init_cells=cells; path=folder/'engine-16384-512-0.stderr.log'
                with w:
                    files.check(); attest(w,ctx.bounded_read(path),prior,cells)
                    obs=ctx.sample(); ctx.require_memory(obs)
                    reserve=256+(FULL_DEBIT if cells==8192 else 0)
                    if obs['ram_mib']<ctx.RAM+reserve or obs['vram_mib']<ctx.VRAM+reserve:
                        raise RuntimeError('READY lacks physical reserve for remaining KV and scratch.')
                    emit('ready',cells=cells,argv=w.process.args,info=w.info,ready=w.ready,instance=w.instance_id,
                         sample=obs,readiness_s=time.monotonic()-started)
                    result=w.infer(text,cap=256,timeout=1780); row=measure(result,expected,n)
                    emit('observed',cells=cells,**row)
                files.check(); final=ctx.bounded_read(path); attest(w,final,prior,cells)
                samples,ram,vram,fault=w.guard.summary(); ssd=final_ssd_report(path)
                if (w.process.poll()!=0 or not samples or fault or ram<ctx.RAM or vram<ctx.VRAM or not ssd
                    or ctx.host_facts()!=host): raise RuntimeError('Guard or final closure mismatch.')
                emit('closed',cells=cells,guard_samples=samples,min_ram_mib=ram,min_vram_mib=vram,
                     stderr_sha256=ctx.sha(final),ssd=ssd,elapsed_s=time.monotonic()-started)
                final_chunks=re.findall(rb'^tier: (\d+) of (\d+) chunks of experts on the card .*?, (\d+) chunks given to the KV, (\d+) taken back; SSD tier:',final,re.M)
                if len(final_chunks)<2: raise ValueError('Missing closing expert/KV movement counters.')
                outcomes.append((row,tuple(map(int,final_chunks[-1]))))
            except BaseException as exc:
                emit('refused',cells=cells,error_type=type(exc).__name__,reason=str(exc)[:240],elapsed_s=time.monotonic()-started); raise
        (elastic,a),(full,b)=outcomes
        if elastic['actual_output']!=full['actual_output'] or a!=b or any(a[2:]):
            raise ValueError('Actual generated lengths or resident expert geometry changed; no matched result.')
        emit('matched',elastic_decode_tps=elastic['decode_tps'],full_decode_tps=full['decode_tps'],
             actual_output=full['actual_output'],fresh_input=n,promoted=False,
             scope='one fixed copy per fresh process; not novel composition')


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--confirmed-private-pair',action='store_true'); cli.add_argument('--long',action='store_true')
    a=cli.parse_args()
    if a.confirmed_private_pair: run(a.long)
    else: print('Plan only: projected 16K at 2048 MiB / ring 256, cold kv-init-cells 8192 vs 16384; identical exact 100+ token copy; --long adds 14K+ fresh context. Requires closed calibrated receipt and matched actual geometry. No model loaded.')

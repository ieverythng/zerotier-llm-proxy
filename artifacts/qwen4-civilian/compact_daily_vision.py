"""Opt-in standalone Compact CPU vision; one cold owner, no service or tools."""

import argparse
from contextlib import contextmanager
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unicodedata

from PIL import Image

import compact_vision_frontier as f
from compare_notice_budget import bounded_read

_RECEIPTS = {
    100000: ('091203', '35f929a972e72bfb5330c07e29bb05348adc4370ca85111cc7bd2760be8f5837'),
    125000: ('091342', 'f61554903baeecc750119bbd47267edd48981a00ac95f515a40ff3b5abd942be'),
    150000: ('091527', 'b91e9ef1877ff198e1e48ff1dc9fca5296452838ece544f4c1fac0965994db11'),
    175000: ('091722', '2364a2b069df1b3b39346f7d3510fdf9a6140017acbaf87411f64dcd777598cf'),
}
# Standard frontier journals only. A driver selects evidence, never admission:
# the complete host tuple, native log, live artifacts and guards must still match.
_DRIVER_RECEIPTS = {
    (175000, '621.47'): ('20261219-002601', '8bd7c96a99f146bab80027078f6fba82e09910f552165cd1a1f90f8a4b30cda5'),
}
MAX_TEXT_BYTES = 2*1024*1024
MAX_PNG_BYTES = 256*1024


def receipt(target, *, driver=None):
    when,digest=_RECEIPTS[target]
    stamp,digest=_DRIVER_RECEIPTS.get((target,driver),('20261208-'+when,digest))
    folder=f.bc.OUT/f'compact-frontier-{stamp}Z'
    manifest=folder/'events.jsonl'; raw=bounded_read(manifest)
    if f.sha(raw)!=digest: raise ValueError('Qualified receipt hash mismatch.')
    rows=[json.loads(line) for line in raw.splitlines()]
    plan,final=rows[0],rows[-1]
    context=f.RUNGS[target]; depth=final['depth']
    log=folder/f'engine-{context}-512-1.stderr.log'; native=bounded_read(log)
    if (plan['stage']!='plan' or 'trial_only' in plan or plan['context']!=context or plan['target_input']!=target
            or final['stage']!='closed' or final['qualified'] is not True or final['pixels_verified'] is not True
            or final['cpu_image_rows']!=[16,16,16] or depth['actual_input']!=target or depth['reused_input']!=0
            or depth['requested_cap']!=f.CAP or depth['image_expansion']!=15 or depth['actual_output']<=100
            or f.sha(native)!=final['stderr_sha256'] or f._NO_SSD not in native or f._BACKOFF.search(native)):
        raise ValueError('Receipt does not attest a clean qualified same-target rung.')
    return plan, {'daily_receipt':manifest,'daily_receipt_log':log}, {'daily_receipt':digest,'daily_receipt_log':f.sha(native)}


def qualified_receipt(target, host):
    # Check the small, pinned journal before reading the model, PLE or CUDA DLLs.
    plan, evidence, pins = receipt(target,driver=host.get('driver'))
    if plan['host'] != host:
        raise ValueError('Current host or native runtime does not match qualification.')
    return plan, evidence, pins


def verified_artifacts(paths, expected):
    """Reject a stale runtime before reading the much larger model and PLE."""
    mismatch = 'Current host or native runtime does not match qualification.'
    def dlls(names):
        return {k for k in names if k.lower().endswith('.dll')}
    if dlls(paths) != dlls(expected) or not paths.keys() <= expected.keys():
        raise ValueError(mismatch)
    # Keep one snapshot across every group and for the lifetime of the owner.
    files = f.bc.ArtifactSnapshot(paths)
    weights = ('vision', 'Compact', 'ple')
    runtime = {k:p for k,p in paths.items() if k not in weights}
    for group in (runtime, *({k:paths[k]} for k in weights)):
        if f.bc.ArtifactSnapshot(group).hashes() != {k:expected[k] for k in group}:
            raise ValueError(mismatch)
        files.check()
    return files


def picked_bytes(path, suffixes, limit):
    path=Path(path)
    if path.suffix.lower() not in suffixes or not path.is_file():
        raise ValueError('Choose an existing file of the supported type.')
    with path.open('rb') as file: data=file.read(limit+1)
    if not 0<len(data)<=limit: raise ValueError('Selected file is empty or outside its size bound.')
    return data


def normalize_png(path):
    raw=picked_bytes(path,{'.png'},MAX_PNG_BYTES)
    with Image.open(io.BytesIO(raw),formats=['PNG']) as image:
        if image.size!=(128,128) or image.n_frames!=1 or image.mode!='RGB' or 'transparency' in image.info:
            raise ValueError('Use one opaque RGB 128×128 PNG.')
        image.load()
        # Reconstruct pixels to discard metadata and attached profiles.
        rgb=Image.frombytes('RGB',image.size,image.tobytes())
    with io.BytesIO() as output:
        rgb.save(output,format='PNG'); return output.getvalue()


class DailySession:
    def __init__(self, worker, folder, target, deadline, sampler):
        self.worker,self.folder,self.target,self.deadline,self.sampler=worker,folder,target,deadline,sampler
        self.process,self.guard=worker.process,worker.guard
        self.active=True; self.faulted=False; self.lock=threading.Lock()

    def check(self):
        if not self.active or self.faulted: raise RuntimeError('Compact session is closed or faulted.')
        f.require_memory(self.sampler())
        n,ram,vram,fault=self.guard.summary()
        if (time.monotonic()>=self.deadline or self.worker.process is not self.process
                or self.worker.guard is not self.guard or self.process.poll() is not None
                or fault or not n or not (1536<=ram<=10**12 and 896<=vram<=10**12)):
            raise RuntimeError('Compact owner, deadline or physical guard failed.')

    def ask(self,text,*,image=None,cap=1024):
        """Return native result for one independent text request and optional picked PNG."""
        if (not isinstance(text,str) or not text.strip() or len(text.encode('utf-8'))>MAX_TEXT_BYTES or '<|' in text
                or any(c not in '\n\r\t' and unicodedata.category(c) in ('Cc','Cf','Cs') for c in text)):
            raise ValueError('Use bounded plain text without reserved or control tokens.')
        pixels=normalize_png(image) if image is not None else None
        return self._ask(text,pixels,cap)

    def _ask(self,text,pixels,cap):
        if type(cap) is not int or not 1<=cap<=f.CAP: raise ValueError('Invalid output cap.')
        if not self.lock.acquire(blocking=False): raise RuntimeError('Compact session already busy.')
        try:
            content=f.parts(text) if pixels is not None else text
            template=len(self.worker.prompt.ids(content,thinking=False)); actual=template+(15 if pixels is not None else 0)
            if not 0<actual<=self.target or actual+cap+f.MARGIN>self.worker.context:
                raise ValueError('Prompt, measured image expansion and output exceed the qualified envelope.')
            try:
                self.check()
                path=self.folder/'request.png' if pixels is not None else None
                if path is not None: path.write_bytes(pixels)
                result=self.worker.infer(content,image=path,cap=cap,thinking=False,timeout=self.deadline-time.monotonic())
                self.check()
                if (result['prompt_ids']!=template or result['prompt_actual']!=actual
                        or type(result['reused']) is not int or not 0<=result['reused']<=actual
                        or (path is not None and (result['reused']!=0 or path.read_bytes()!=pixels))
                        or type(result['completion']) is not int or not 0<=result['completion']<=cap
                        or result['finish'] not in ('stop','length')):
                    raise RuntimeError('Native usage or image expansion did not match the admitted request.')
                return result
            except BaseException:
                self.faulted=True
                raise
        finally:
            self.lock.release()


def pixel_smoke(session):
    question='What is the solid color in this image? Answer with exactly RED or BLUE.'
    for color,rgb in (('RED',(255,0,0)),('BLUE',(0,0,255))):
        result=session._ask(question,f.color_png(rgb),128)
        if result['text'].strip()!=color or result['finish']!='stop': raise RuntimeError('Cold paired pixel smoke did not qualify.')


class DailyEngine(f.FrontierEngine):
    # Single serving lock. Nothing is armed for startup canaries, interactive
    # use or shutdown. Leave the pinned engine's write and timeout path intact.
    before_generate=None

    def _send(self,command,deadline):
        if self.before_generate is not None and command.startswith('GEN '):
            self.before_generate()
        return super()._send(command,deadline)


@contextmanager
def daily_session(target=100000, *, prompt_factory=f.VerbatimPrompt):
    """Yield a verified DailySession. Caller must opt in and never share it across threads."""
    bc=f.bc; context=f.RUNGS[target]
    host=bc.host_facts()
    plan,evidence,pins=qualified_receipt(target,host)
    prior,end=f.historical(bc.OUT/f.RECEIPT)
    life=bc.StackLifecycle(registry_path=bc.HOST/'config/models.json',state_dir=bc.HOST/'.runtime/local-stack',runtime_root=bc.HOST)
    bc.require_stopped(life.status()); f.startup_gate(bc.sample(),prior,end,context,managed_host=host)
    paths=bc.paths(); paths.pop('Balanced'); paths.pop('workload')
    paths.update(Compact=bc.DATA/'Qwen4-35B-A3B-Compact.strata',vision=f.VISION,bench=bc.OUT/'bench.py',**evidence)
    files=verified_artifacts(paths,{**plan['sha256'],**pins})
    if bc.host_facts()!=host:
        raise ValueError('Current host or native runtime does not match qualification.')
    def stable():
        files.check()
        if bc.host_facts()!=host: raise RuntimeError('Host identity changed.')
    def reserved(observed):
        f.startup_gate(observed,prior,end,context,managed_host=host)
        stable()
        f.startup_gate(bc.sample(),prior,end,context,managed_host=host)
    with tempfile.TemporaryDirectory(prefix='watson-compact-daily-') as tmp:
        folder=Path(tmp)
        from balanced_proxy_chain import _secure
        _secure(folder)
        deadline=time.monotonic()+f.TIMEOUT
        engine=DailyEngine(folder,prompt_factory(),context,512,True,tier='Compact',compact_frontier=True,
                                notice_preflight=reserved,stress_deadline=deadline)
        log=folder/f'engine-{context}-512-1.stderr.log'
        try:
            with engine as worker:
                stable(); f.native_ready(worker,bounded_read(log))
                session=DailySession(worker,folder,target,deadline,bc.sample)
                try:
                    pixel_smoke(session)
                    if [int(v) for v in f._CPU_IMAGE.findall(bounded_read(log))]!=[16,16]:
                        raise RuntimeError('Native cold CPU pixel projection not verified.')
                    yield session
                finally: session.active=False
        finally:
            if engine.process is not None:
                bc.require_stopped(life.status())
                if engine.process.poll()!=0: raise RuntimeError('Owned Compact exit was not clean.')
                raw=bounded_read(log)
                count,ram,vram,fault=engine.guard.summary()
                if (f._NO_SSD not in raw or any(int(v) for v in f._SSD.findall(raw)) or f._BACKOFF.search(raw)
                        or fault or not count or not (1536<=ram<=10**12 and 896<=vram<=10**12)):
                    raise RuntimeError('Final zero-SSD or physical guard evidence missing.')


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--run',action='store_true',required=True)
    cli.add_argument('--target',type=int,choices=f.RUNGS,default=100000)
    cli.add_argument('--cap',type=int,default=1024)
    cli.add_argument('--text-file',type=Path)
    cli.add_argument('--image',type=Path)
    args=cli.parse_args()
    if not 1<=args.cap<=f.CAP: cli.error('Choose a cap from 1 to 20000.')
    try:
        text=picked_bytes(args.text_file,{'.txt','.md'},MAX_TEXT_BYTES).decode('utf-8-sig') if args.text_file else None
        with daily_session(args.target) as session:
            print('Compact verified; each line is independent. /quit exits.',flush=True)
            while True:
                line=text if text is not None else f.bc.terminal_io(lambda:sys.stdin.readline(MAX_TEXT_BYTES+1),
                            session.worker,session.deadline)
                if not line or line.strip()=='/quit': break
                try:
                    result=session.ask(line,image=args.image,cap=args.cap)
                    print(''.join(c for c in result['text'] if c in '\n\t' or unicodedata.category(c) not in ('Cc','Cf','Cs')),flush=True)
                except ValueError:
                    if session.faulted: raise
                    print('Input refused: check text, image type and token envelope.',file=sys.stderr)
                if text is not None: break
        print('Owned Compact closed and verified.',flush=True)
    except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
        cli.exit(1,f'Compact session refused or stopped ({type(exc).__name__}). No retry.\n')


if __name__=='__main__': main()

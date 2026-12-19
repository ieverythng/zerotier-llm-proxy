"""Private in-process console for the verified civilian Strata profile."""
import argparse
import time
import unicodedata
from pathlib import Path

from bench import DATA, ENGINE, HOST, OUT, PACK, PLE, VISION, Engine, Prompt, StackLifecycle, sample


def clean(text):
    return ''.join(ch for ch in text if ch in '\n\t' or unicodedata.category(ch) not in ('Cc','Cf'))


def main():
    cli=argparse.ArgumentParser(description='Civilian Qwen4; private stdio, never the Watson catalog')
    cli.add_argument('--check',action='store_true',help='check offline files and prompt rendering; do not launch')
    cli.add_argument('--vision',action='store_true',help='tested 8K CPU-vision profile instead of 100K text')
    source = cli.add_mutually_exclusive_group()
    source.add_argument('--catalog',type=Path); source.add_argument('--personal',action='store_true')
    cli.add_argument('--profile'); cli.add_argument('--preset'); cli.add_argument('--repository'); cli.add_argument('--expected-preview')
    cli.add_argument('--measure',action='store_true',help='one synthetic text trial, or two cold image trials for CPU vision; no chat history')
    cli.add_argument('--onboard',choices=['fit','exact'],help='bounded text depth qualification; never chat')
    cli.add_argument('--switch-root',type=Path,help='review a guarded shared-to-private round trip on the canonical local runtime')
    a=cli.parse_args()
    if a.measure and a.onboard: cli.error('Choose one measurement action.')
    measuring = bool(a.measure or a.onboard)
    if a.switch_root and (measuring or a.switch_root.resolve()!=HOST.resolve()):
        cli.error('Switch requires the canonical runtime and a private chat, not a measurement.')
    if a.switch_root and not a.check:
        import sys
        if not (sys.stdin.isatty() and sys.stdout.isatty()): cli.error('A live terminal is required to confirm a switch.')
    if (measuring or a.switch_root) and not a.profile: cli.error('A selected profile is required.')
    context, cap, vision = (8192 if a.vision else 100352), 512, a.vision
    if a.profile:
        from local_stack.civilian_profiles import CATALOG, digest, preview, read_catalog, read_json
        from local_stack.civilian_admission import compact_session
        from local_stack.civilian_personal import PersonalCatalog
        def resolve():
            path = PersonalCatalog.for_runtime(HOST).latest() if a.personal else (a.catalog or CATALOG)
            return preview(read_catalog(path),a.profile,a.preset,repository=a.repository)
        selected = resolve()
        from local_stack.civilian_onboarding import approval, depth_plan, make_probe, run_stages
        from local_stack.civilian_measure import measurement_action
        kind = 'switch-preview' if a.switch_root else (measurement_action(selected) if a.measure else 'confirmation')
        expected = approval(selected,a.onboard) if a.onboard else digest(kind,selected)
        if a.vision or a.expected_preview != expected:
            cli.error('Confirmed preview no longer matches; reopen the picker.')
        context, cap, vision = compact_session(selected,qualifying=bool(a.onboard or kind=='measure-trays-v1'))
    elif any((a.personal, a.catalog, a.preset, a.repository, a.expected_preview)):
        cli.error('A confirmed profile is required.')
    for path in (ENGINE,PACK,PLE,DATA/'tokenizer/tokenizer.json',DATA/'tokenizer/chat_template.jinja',*([VISION] if vision else [])):
        if not path.is_file(): raise SystemExit('Missing verified stock Qwen4 artifact: '+path.name)
    if measuring or a.switch_root:
        from local_stack.civilian_measure import ArtifactSnapshot, host_facts, measure
        from local_stack.civilian_evidence import EvidenceStore
        paths = {'engine':ENGINE,'weights':PACK,'ple':PLE,'tokenizer':DATA/'tokenizer/tokenizer.json',
                 'template':DATA/'tokenizer/chat_template.jinja','build':ENGINE.parent/'BUILD.json',
                 'bench':OUT/'bench.py','measurement':Path(__file__).resolve().parents[2]/'local_stack/civilian_measure.py'}
        if a.onboard: paths['fixture']=paths['measurement'].with_name('civilian_onboarding.py')
        elif a.measure and vision: paths['fixture']=paths['measurement'].with_name('civilian_vision.py')
        paths.update({p.name:p for p in ENGINE.parent.glob('*.dll')})
        if vision: paths['vision']=VISION
        artifacts = ArtifactSnapshot(paths)
    prompt=Prompt()
    assert 10<len(prompt.ids('For a bakery ledger, reply only OAK.'))<128
    if a.switch_root:
        import tempfile
        from local_stack.civilian_switch import switch_session
        life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
        def confirm(review):
            print(review,flush=True)
            if a.check:
                print('Read-only switch check. No release requested.')
                return False
            try: return input('Type SWITCH to interrupt shared service and return on exit > ').strip()=='SWITCH'
            except (EOFError,KeyboardInterrupt): return False
        def native():
            loc=Path(tempfile.mkdtemp(prefix='switch-',dir=OUT))
            run_console(loc,prompt,context,cap,vision,check_ready=artifacts.check)
        import signal
        from functools import wraps
        old_signal = signal.getsignal(signal.SIGINT)
        def interruptible(fn):
            @wraps(fn)
            def call(*args):
                signal.signal(signal.SIGINT,old_signal)
                try: return fn(*args)
                finally: signal.signal(signal.SIGINT,signal.SIG_IGN)
            return call
        # Interruptible at the prompt and inside native chat, not while collecting the release/return ACK.
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        try:
            outcome=switch_session(selected,lifecycle=life,resolve=resolve,check_files=artifacts.check,sample=sample,
                                   run_native=interruptible(native),confirm=interruptible(confirm))
        finally:
            signal.signal(signal.SIGINT,old_signal)
        if outcome=='cancelled':
            print('Cancelled; shared source not released.')
            if not a.check: raise SystemExit(3)
        return
    if a.check:
        if a.onboard:
            depths = depth_plan(selected,a.onboard)
            for depth in depths: make_probe(depth,lambda text:len(prompt.ids(text)))
            print(f'Tokenizer-verified fresh input plan: {depths}; unchanged output ceiling {cap}. No inference.')
        if a.measure and vision:
            import io
            from PIL import Image
            from local_stack.civilian_vision import image_probe
            for case in range(2):
                tray=image_probe(case,'0'*32)
                with Image.open(io.BytesIO(tray.png)) as frame:
                    frame.load()
                    if frame.size != (192,96): raise ValueError('Unexpected tray geometry.')
            template_input=len(prompt.ids([{'type':'image'},{'type':'text','text':tray.text}]))
            print(f'Two fixed CPU-image cases decoded; {template_input} template tokens each; expanded input unmeasured; {cap:,} output ceiling each.')
        print('Isolated Qwen4 profile files ready; no socket, service, or GPU started.')
        return
    life=StackLifecycle(registry_path=HOST/'config/models.json',state_dir=HOST/'.runtime/local-stack',runtime_root=HOST)
    if life.status().get('state')!='stopped':
        raise SystemExit('Watson has not been verified stopped. Stop the shared stack explicitly in an approved maintenance window, then reopen this separate profile.')
    if measuring:
        print('Hashing the engine and model files for this measurement; no model loaded yet.',flush=True)
        facts=host_facts(); hashes=artifacts.hashes()
        build_json=read_json(paths['build']); build=build_json['version']+'-'+build_json['commit']
    loc=OUT/time.strftime('terminal-%Y%m%d-%H%M%SZ',time.gmtime()); loc.mkdir(exist_ok=False)
    print(f'Starting civilian Strata · requested {context:,} positions · output ceiling {cap:,}.')
    if a.onboard:
        import json
        store=EvidenceStore(HOST/'.runtime/civilian-watson/evidence')
        def stage(depth):
            probe=make_probe(depth,lambda text:len(prompt.ids(text)))
            directory=loc/str(depth); directory.mkdir()
            artifacts.check()
            # Cold per-stage process; each start rechecks live ownership and startup RAM/VRAM.
            with Engine(directory,prompt,context,512,vision) as engine:
                receipt=measure(selected,probe=probe,engine=engine,artifacts=artifacts,hashes=hashes,host=facts,
                                probe_host=host_facts,sample=sample,store=store,build=build)
            return read_json(receipt)['source']
        def report(event):
            encoded=json.dumps(event,ensure_ascii=True,allow_nan=False)
            with (loc/'onboarding.jsonl').open('a',encoding='utf-8') as stream: stream.write(encoded+'\n')
            print(encoded,flush=True)
        verified=run_stages(selected,a.onboard,stage,report)
        if verified != depth_plan(selected,a.onboard)[-1]:
            raise SystemExit('Stopped before the requested target. Earlier passes remain historical; no model selected.')
        return
    if a.measure:
        store=EvidenceStore(HOST/'.runtime/civilian-watson/evidence')
        if vision:
            from local_stack.civilian_vision import run_pair
            def trial(tray,path):
                if digest(measurement_action(selected),resolve()) != expected:
                    raise ValueError('Selected profile changed; no further trial.')
                artifacts.check()
                with Engine(path.parent,prompt,context,512,True) as engine:
                    receipt=measure(selected,image_case=(tray,path),engine=engine,artifacts=artifacts,hashes=hashes,
                                    host=facts,probe_host=host_facts,sample=sample,store=store,build=build)
                source=read_json(receipt)['source']
                print(f"Tray {tray.case+1}/2: correct={source['correct']}; {source['actual_input']} expanded input, "
                      f"{source['actual_output']} generated. Receipt {receipt.name}",flush=True)
                return source
            if run_pair(loc,trial) is not True:
                raise SystemExit('Image pair did not qualify; inspect the receipts. No preset or admission changed.')
            print('Both image answers matched on independent cold instances. This verifies only the fixed tray task.')
            return
        with Engine(loc,prompt,context,512,vision) as server:
            target=measure(selected,engine=server,artifacts=artifacts,hashes=hashes,host=facts,probe_host=host_facts,
                           sample=sample,store=store,build=build)
        row=read_json(target)['observation']
        print(f"Text trial: correct={row['correct']}; actual {row['actual_input']} in / {row['actual_output']} out; receipt {target.name}")
        return
    run_console(loc,prompt,context,cap,vision)


def run_console(loc,prompt,context,cap,vision,*,check_ready=None):
    with Engine(loc,prompt,context,512,vision) as server:
        if check_ready:
            check_ready()
        print(f'Strata READY · {context:,} positions · exclusive host reservation · /quit releases this session.')
        if vision: print('/image loads an explicitly selected local picture for one question.')
        elif cap >= 32: print('/dsh-check runs one authenticated bakery-ticket probe through the installed Desktop adapter; no agent or saved alias.')
        while True:
            try: text=input('Qwen4 > ').strip()
            except (EOFError,KeyboardInterrupt):break
            if text in ('/quit','/exit'):break
            if not text:continue
            if text=='/dsh-check':
                if vision or cap < 32:
                    print('A text preset with at least 32 output tokens is required.');continue
                from local_stack.civilian_provider import check_resident
                result=check_resident(server,cap,sample)
                print(f"Desktop adapter {result['adapter_version']} verified the fixed answer: {result['fresh_input']} fresh input, "
                      f"{result['actual_output']} generated tokens. No shared provider was changed.")
                continue
            picture=None
            if text=='/image':
                if not vision:
                    print('Launch with -CivilianVision to enable an image.');continue
                from PIL import Image, ImageOps
                candidate=Path(input('Local PNG or JPEG path > ').strip().strip('"'))
                if not candidate.is_absolute() or len(candidate.drive)!=2 or candidate.drive[1]!=':' or candidate.suffix.lower() not in ('.png','.jpg','.jpeg'):
                    print('Choose an absolute local PNG or JPEG path.');continue
                try:
                    if not candidate.is_file() or candidate.stat().st_size>16*2**20:raise ValueError('image missing or over 16 MiB')
                    with Image.open(candidate,formats=['PNG','JPEG']) as im:
                        if im.width*im.height>16_000_000:raise ValueError('too many source pixels')
                        im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((1024,1024));picture=loc/'image.png';im.save(picture)
                except (OSError,ValueError,Image.DecompressionBombError) as exc:
                    print('Cannot prepare image: '+clean(str(exc)));continue
                text=input('Question about this picture > ').strip()
                if not text:continue
            if len(text)>400000 or '<|' in text or any(unicodedata.category(ch) in ('Cc','Cf') for ch in text):
                print('Request refused by local input guard (too long or contains reserved/control text).');continue
            try:
                content=[{'type':'image'},{'type':'text','text':text}] if picture else text
                res=server.infer(content,cap=cap,image=picture)
            except ValueError as exc:
                print('Request refused: '+clean(str(exc)));continue
            print(clean(res['text']) or '[no visible answer]')
            mem=sample()
            print(f"[{res['finish']} · {res['wall_s']:.2f} s · {res['decode_tps']} tok/s decode · free RAM/VRAM {mem['ram_mib']}/{mem['vram_mib']} MiB]")


if __name__=='__main__':
    try: main()
    except (OSError,RuntimeError) as exc:raise SystemExit(clean(str(exc)))

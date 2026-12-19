"""One stock Compact text measurement. Not a context, vision, or sustained-output certificate."""
from datetime import datetime, timezone
import hashlib
import os
import platform
import re
import subprocess
import uuid

from .civilian_admission import compact_session, require_compact_ready, require_memory
from .civilian_profiles import deployment_key, digest, number

WORKLOAD = 'bakery-ticket-copy-v1'
QUESTION = 'The bakery ticket reads ALDER-739. Copy only its ticket code.'
EXPECTED = 'ALDER-739'


def measurement_action(selection):
    return 'measure-trays-v1' if selection['requested_configuration']['vision_mode'] == 'cpu' else 'measurement'


def _stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class ArtifactSnapshot:
    """Hash streams with bounded memory; reject replacement before or during a trial."""
    def __init__(self, paths):
        self.paths = dict(paths)
        self.stamps = {key:_stamp(path.stat()) for key,path in self.paths.items()}

    def check(self):
        if any(_stamp(path.stat()) != self.stamps[key] for key,path in self.paths.items()):
            raise ValueError('Artifact changed since measurement preparation; discard trial.')

    def hashes(self):
        result = {}
        for key, path in self.paths.items():
            h = hashlib.sha256()
            with path.open('rb') as stream:
                if _stamp(os.fstat(stream.fileno())) != self.stamps[key]:
                    raise ValueError('Artifact replaced before hashing.')
                for block in iter(lambda: stream.read(1024*1024), b''):
                    h.update(block)
            result[key] = h.hexdigest()
        self.check()
        return result


def host_facts():
    """Single-GPU Windows observer. Raw machine and GPU identifiers stay out of receipts."""
    import winreg
    from .runtime import _memory_snapshot
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography', access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        guid, _ = winreg.QueryValueEx(key, 'MachineGuid')
    gpu = subprocess.run(['nvidia-smi','--query-gpu=uuid,driver_version,memory.total','--format=csv,noheader,nounits'],
                         check=True, capture_output=True, text=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
    rows = gpu.stdout.strip().splitlines()
    if len(rows) != 1:
        raise ValueError('Single-GPU identity required for measurement.')
    device, driver, vram = (v.strip() for v in rows[0].split(','))
    if not re.fullmatch(r'GPU-[0-9a-fA-F-]{36}',device) or not re.fullmatch(r'[0-9.]+',driver):
        raise ValueError('Unrecognized GPU identity or driver.')
    physical_ram = _memory_snapshot()[1]
    if not physical_ram or int(vram) <= 0:
        raise ValueError('Missing physical memory capacity.')
    return dict(host_id=digest('host',str(uuid.UUID(guid))), gpu_id=digest('gpu',device), driver=driver,
                platform_revision=digest('platform',[platform.version(),platform.machine(),platform.processor(),physical_ram,int(vram)]))


def measure(selection, *, engine, artifacts, hashes, host, probe_host, sample, store, build, probe=None, image_case=None):
    from .civilian_onboarding import DEPTH_WORKLOAD
    context, cap, vision = compact_session(selection,qualifying=probe is not None or image_case is not None)
    tray = None
    if image_case is not None:
        from .civilian_vision import IMAGE_WORKLOAD, image_probe
        tray, path = image_case
        if not vision or probe is not None or tray != image_probe(tray.case,tray.pair_id) or 'vision' not in hashes:
            raise ValueError('Paired image measurement requires the fixed CPU-vision configuration.')
        tray.verify_file(path)
    workload_probe = tray or probe
    question, expected = (QUESTION,EXPECTED) if workload_probe is None else (workload_probe.text,workload_probe.expected)
    if engine.context != context or engine.chunk != 512 or engine.vision != vision or engine.process.poll() is not None:
        raise ValueError('Owned native instance does not match the confirmed measurement.')
    require_compact_ready(engine.info, engine.ready, context=context, chunk=512, vision=vision)
    observed = dict(part.split('=',1) for part in engine.info.split()[1:])
    deployment = {**host, 'engine_build':build, 'artifact_hashes':hashes,
                  'effective_settings':{**{'info.'+k:v for k,v in observed.items()}, 'context':context,
                    'vram_reserve_mib':2048,'ram_reserve_mib':3277,'kv':'int8','ple_io':'direct','parallel':1,
                    'vision_placement':'cpu' if vision else 'off','temperature':0,'seed':13,'thinking':False}}
    key = deployment_key(selection['configuration_id'], deployment)
    selection = {**selection,'deployment_key':key}
    artifacts.check()
    if host != probe_host():
        raise ValueError('Deployment changed before measurement.')
    before = sample(); require_memory(before)
    invocation = uuid.uuid4().hex
    started = datetime.now(timezone.utc).isoformat()
    if tray:
        result = engine.infer([{'type':'image'},{'type':'text','text':question}],cap=cap,image=path)
        tray.verify_file(path)
    else:
        result = engine.infer(question, cap=cap)
    after = sample(); require_memory(after)
    n, ram, vram, fault = engine.guard.summary()
    if fault or not n or engine.process.poll() is not None or probe_host() != host:
        raise ValueError('Measurement owner, host or watchdog not verified; no fit recorded.')
    artifacts.check()
    total = number(result['prompt_actual'], 1, context-cap, integer=True)
    reused = number(result['reused'], 0, total, integer=True)
    correct = result['text'].strip() == expected
    # Keep only allowlisted measurements. Ordinary operator input/output is never a source.
    source = {'schema_version':'watson.native_text_source/v1','invocation_id':invocation,'instance_id':engine.instance_id,
              'started_at':started,'ended_at':datetime.now(timezone.utc).isoformat(),'workload_id':WORKLOAD,
              'configuration_id':selection['configuration_id'],'deployment_key':key,'input_kind':'text',
              'prompt_sha256':hashlib.sha256(question.encode()).hexdigest(),'expected_sha256':hashlib.sha256(expected.encode()).hexdigest(),
              'answer_sha256':hashlib.sha256(result['text'].strip().encode()).hexdigest(),'requested_output':cap,
              'actual_input':total,'fresh_input':total-reused,'reused_input':reused,'actual_output':result['completion'],
              'prefill_ms':result['prefill_ms'],'decode_ms':result['decode_ms'],'wall_s':result['wall_s'],
              'memory_scope':'session_start_through_trial_end','guard_samples':n,
              'min_ram_mib':min(ram,before['ram_mib'],after['ram_mib']),'min_vram_mib':min(vram,before['vram_mib'],after['vram_mib']),
              'first_token_s':result['first_token_s'],'prefill_tps':result['prefill_tps'],'decode_tps':result['decode_tps'],
              'correct':correct,'stop_reason':result['finish']}
    if tray:
        template_input = number(result['prompt_ids'],1,total-1,integer=True)
        source.update(schema_version='watson.native_image_source/v1',workload_id=IMAGE_WORKLOAD,input_kind='image_text',
                      pair_id=tray.pair_id,image_case=tray.case,image_sha256=tray.image_sha256,
                      template_input=template_input,image_expansion=total-template_input)
    if probe is not None:
        source.update(schema_version='watson.native_depth_source/v1',workload_id=DEPTH_WORKLOAD,
                      planned_depth=probe.depth,fixture_words=probe.words)
    for name in ('prefill_ms','decode_ms','wall_s'):
        number(source[name],0,1e12)
    return store.record_native(selection,deployment,source)

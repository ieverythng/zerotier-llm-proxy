"""Pinned, private synthetic-profile opt-in for Balanced at one exact rung."""

from dataclasses import dataclass
import json
import os
import stat

from bench import Engine
from balanced_warm_trial import (expert_bytes, private_profile, profile_attestation, profile_mass,
                                 sha, slab_geometry, startup_chunks)
from compare_notice_budget import bounded_read, placement
from compare_ring_at_boundary import gpu_count

BUDGET = 3328
LABEL = 'experimental-mixed-placement'
MARKER = 'WATSON_BALANCED_MIXED_GENERATION'
PROFILE = 'balanced-access-20261208-002042Z/3-learn/routing.usage'
TRIAL = 'balanced-access-20261208-005210Z/trials.jsonl'
PROFILE_SHA = '367da77b17856f2a4b676cf90817cfb4b47d4781ee9436c5e0538e7ba9aec9b4'
TRIAL_SHA = 'eba9d1163a98e664e4c2fff95e57b653197828de1d92ccb871cc2383d96e253b'


def owner_environment(source, generation, mixed):
    env = {k:v for k,v in source.items() if k.upper()!=MARKER}
    if mixed: env[MARKER]=generation
    return env


def consume_marker(env, generation):
    values = [env.pop(key) for key in list(env) if key.upper()==MARKER]
    if not values: return False
    if values != [generation]: raise ValueError('Mixed opt-in is not bound to this owner generation.')
    return True


def project_mixed(project, source, observed):
    result=project(source,observed)
    if result['projected_ram_mib']<2048:
        raise RuntimeError('Exact mixed budget requires 2048 MiB projected free RAM.')
    return result


@dataclass(frozen=True)
class MixedEvidence:
    raw_profile: bytes
    mass: float
    slabs: tuple
    chunks: tuple
    gpu: int
    pinned: int
    disk: int
    min_ram: float
    min_vram: float

    def create_clone(self, folder):
        clone=(folder/'routing.usage').resolve()
        private_profile(folder,clone)
        with clone.open('xb') as f: f.write(self.raw_profile)
        clone.chmod(stat.S_IREAD)
        clone.with_name('routing.usage.tmp').mkdir()  # native cannot open this sibling for write
        self.check_clone(clone)
        return clone

    def check_clone(self, clone):
        blocker=clone.with_name('routing.usage.tmp')
        if (clone.is_symlink() or blocker.is_symlink() or not blocker.is_dir()
                or clone.stat().st_mode & stat.S_IWRITE or bounded_read(clone)!=self.raw_profile):
            raise RuntimeError('Private mixed profile integrity or write block is unverified.')

    def check_native(self, worker, log, clone):
        self.check_clone(clone)
        disk,backoff=placement(log,BUDGET); gpu=gpu_count({'info':worker.info})
        slabs=tuple(map(tuple,slab_geometry(log)))
        if (backoff or (gpu,10240-gpu-disk,disk)!=(self.gpu,self.pinned,self.disk)
                or slabs!=self.slabs or startup_chunks(log)!=self.chunks):
            raise RuntimeError('Exact qualified mixed placement was not reproduced.')
        mass=profile_attestation(log,'warm',clone,self.mass)
        return dict(vram_experts=gpu,pinned_experts=self.pinned,ssd_experts=disk,card_chunks=self.chunks[0],
                    total_expert_chunks=self.chunks[1],profile_sha256=PROFILE_SHA,profile_loaded_tokens=mass)


def load_evidence(out, source):
    stock=bounded_read(out/'notice-run-20261206-053540Z/balanced-3328/Balanced/engine-8192-512-0.stderr.log')
    raw=bounded_read(out/PROFILE); trial=bounded_read(out/TRIAL)
    if sha(stock)!=source['source_sha256']['stderr'] or sha(raw)!=PROFILE_SHA or sha(trial)!=TRIAL_SHA:
        raise ValueError('Mixed evidence or historical source hash changed.')
    mass=profile_mass(raw,expert_bytes(stock))
    rows=[json.loads(line) for line in trial.splitlines()]
    plan=rows[0]; ready,closed=([r for r in rows if r.get('arm')=='mixed' and r.get('stage')==stage]
                                for stage in ('ready','closed'))
    if (source['budget_mib']!=BUDGET or plan.get('budget')!=BUDGET or plan.get('model')!=source['weights_sha256']
            or plan.get('arms')!=['stock','mixed','stock'] or len(ready)!=1 or len(closed)!=1):
        raise ValueError('Mixed evidence does not bind to the selected stock pack and budget.')
    arm,end=ready[0],closed[0]; proof=end['profile']
    if (arm['i']!=end['i'] or arm['requested_swaps']!=64 or sum(arm[k] for k in ('gpu','pinned','ssd'))!=10240
            or proof['mode']!='frozen-clone' or proof['sha256']!=PROFILE_SHA or proof['profile_token_mass']!=mass
            or abs(proof['native_tracked_tokens']-mass)>0.5 or end['min_ram']<1792 or end['min_vram']<1024):
        raise ValueError('Mixed calibration or closure evidence does not match.')
    return MixedEvidence(raw,mass,tuple(map(tuple,arm['slabs'])),tuple(arm['chunks']),arm['gpu'],arm['pinned'],
                         arm['ssd'],end['min_ram'],end['min_vram'])


class MixedEngine(Engine):
    def __init__(self, directory, prompt, *, clone, preflight, deadline):
        self._profile=private_profile(directory,clone)
        super().__init__(directory,prompt,8192,512,False,tier='Balanced',stress_budget_mib=BUDGET,
                         notice_ring_slots=256,notice_preflight=preflight,stress_deadline=deadline)

    def usage_profile_arg(self):
        return self._profile

    def trial_environment(self):
        return {k:v for k,v in os.environ.items() if not k.upper().startswith('STRATA_')}

"""Compare operator presets using verified, like-for-like *historical* receipts. Never admit work."""
from collections import defaultdict

from .civilian_admission import EARLY_ABORT, FLOORS
from .civilian_measure import WORKLOAD
from .civilian_vision import IMAGE_WORKLOAD, paired_verdict
from .civilian_onboarding import DEPTH_WORKLOAD
from .civilian_profiles import METRICS, fields, preview, resolved_thresholds, token


HOST_FIELDS = ('host_id', 'gpu_id', 'driver', 'platform_revision')


def _worst(sources, key, choose):
    values = [s[key] for s in sources]
    return None if any(v is None for v in values) else choose(values)


def _at_depth(sources, modes, limits):
    """Use every repeat at this deployment/depth; never borrow speed from a shallower run."""
    first = sources[0]
    depth = min(s['fresh_input'] for s in sources)
    image_task = first['workload_id'] == IMAGE_WORKLOAD
    decode = _worst(sources, 'decode_tps', min)
    ttft = _worst(sources, 'first_token_s', max)
    throughput = _worst(sources, 'prefill_tps', min)
    # Image proficiency is scoped to the paired tray check; text remains untested for vision.
    metrics = dict(input_context=depth, decode=decode, prefill=throughput, vision=None,
                   first_token_s=ttft, decode_target_met=None if decode is None else decode >= limits['target_decode_tps'])
    reasons = []
    if not all(s['correct'] is True and s['actual_output'] > 0 and s['stop_reason'] in ('stop','eos') for s in sources):
        reasons.append('incorrect, truncated or incomplete trial')
    if min(s['min_ram_mib'] for s in sources) < FLOORS[0] or min(s['min_vram_mib'] for s in sources) < FLOORS[1]:
        reasons.append('physical memory floor missed')
    if modes['input_context'] == 'require' or modes['prefill'] == 'require':
        required = limits['minimum_input_tokens']
        if required is None:
            reasons.append('set a fresh input target')
        elif depth < required:
            reasons.append('fresh input below target depth')
    if modes['decode'] == 'require' and (decode is None or decode < limits['minimum_decode_tps']):
        reasons.append('decode floor unverified')
    if modes['prefill'] == 'require' and (ttft is None or ttft > limits['maximum_first_token_s']):
        reasons.append('target-depth first-token limit unverified')
    if image_task:
        metrics['vision'] = paired_verdict(sources)
        if metrics['vision'] is None:
            reasons.append('paired image trial incomplete, reused or mismatched')
        if any(s['min_ram_mib'] < EARLY_ABORT[0] or s['min_vram_mib'] < EARLY_ABORT[1] for s in sources):
            reasons.append('paired trial missed its early-abort margin')
    elif modes['vision'] == 'require':
        reasons.append('image correctness untested')
    return dict(metrics=metrics,eligible=not reasons,reasons=reasons,repeats=len(sources))


def _score(row, order):
    # Nonnegative measurements: missing is ordered below any observed value;
    # zero is still a measurement. Display never turns missing into zero.
    return tuple(-1 if row['metrics'][m] is None else row['metrics'][m] for m in order)


def compare(catalog, profile_id, host, verified_rows, *, preset_id=None, repository=None, depth_trials=False):
    """verified_rows is EvidenceStore.native_rows or a fixture at the verified-receipt seam."""
    fields(host, HOST_FIELDS)
    for key in HOST_FIELDS:
        token(host[key])
    selected = preview(catalog, profile_id, preset_id, repository=repository)
    images = not depth_trials and selected['requested_configuration']['vision_mode'] == 'cpu'
    workload = DEPTH_WORKLOAD if depth_trials else IMAGE_WORKLOAD if images else WORKLOAD
    profile = next(p for p in catalog['profiles'] if p['profile_id'] == profile_id)
    prefs = selected['preferences']; modes = prefs['criteria']; limits = resolved_thresholds(prefs)
    cap = selected['requested_configuration']['output_ceiling']
    order = [m for m in prefs['priority_order'] if modes[m] != 'ignore']
    output = []
    for member in profile['preset_ids']:
        candidate = preview(catalog,profile_id,member,repository=repository)
        deployments = defaultdict(lambda: defaultdict(list))
        if candidate['requested_configuration']['output_ceiling'] == cap:
            for receipt in verified_rows(candidate):
                s, dep = receipt['source'], receipt['deployment']
                if (any(dep[k] != host[k] for k in HOST_FIELDS) or s['workload_id'] != workload or (depth_trials and s['fresh_input'] != s['planned_depth']) or
                        s['requested_output'] != cap or s['input_kind'] != ('image_text' if images else 'text') or
                        (not images and s['reused_input'] != 0)):
                    continue
                # The fixed image task has one bucket: never hide an orphan or a failed repeat by changing depth.
                deployments[receipt['observation']['deployment_key']][0 if images else s['fresh_input']].append(s)
        if not deployments:
            why = 'different output allowance' if candidate['requested_configuration']['output_ceiling'] != cap else 'no comparable receipt on this host/GPU'
            output.append(dict(preset_id=member,deployment_key=None,eligible=False,reasons=[why],
                               metrics=dict.fromkeys((*METRICS,'first_token_s','decode_target_met')),repeats=0))
            continue
        for key, depths in sorted(deployments.items()):
            cases = [_at_depth(depths[d],modes,limits) for d in sorted(depths,reverse=True)]
            passing = [r for r in cases if r['eligible']]
            # Equal scores retain the deepest qualifying observation, without scoring ignored criteria.
            best = max(passing,key=lambda r:_score(r,order)) if passing else cases[0]
            output.append(dict(preset_id=member,deployment_key=key,**best))
    output.sort(key=lambda r:(r['eligible'],_score(r,order) if r['eligible'] else ()),reverse=True)
    eligible = [r for r in output if r['eligible']]
    leaders = []
    if eligible and order and any(eligible[0]['metrics'][m] is not None for m in order):
        top = _score(eligible[0],order)
        leaders = [r for r in eligible if _score(r,order)==top]
    return dict(schema_version='watson.historical_comparison/v1',profile_id=profile_id,workload_id=workload,
                output_ceiling=cap,thresholds=limits,priority_order=order,rows=output,
                leaders=[dict(preset_id=r['preset_id'],deployment_key=r['deployment_key']) for r in leaders],
                winner=leaders[0]['preset_id'] if len(leaders)==1 else None,admission_status='not_requested')

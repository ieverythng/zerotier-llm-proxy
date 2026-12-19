"""Portable operator choices and historical evidence, never authority to run a backend."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path

METRICS = ('input_context', 'decode', 'prefill', 'vision')
CATALOG = Path(__file__).resolve().parents[1] / 'config' / 'civilian-profiles.json'
POLY_BACKEND, POLY_MODEL = 'polystrata-loopback', 'inkling2-unbound-fast'
POLY_PROFILE, POLY_TITLE = 'watson', 'Inkling Unbound Fast · PolyStrata'
POLY_CONTEXT, POLY_OUTPUT = 150016, 10000


def fail(message):
    raise ValueError(message)


def fields(obj, required, optional=()):
    if not isinstance(obj, dict) or set(required) - obj.keys() or obj.keys() - set(required) - set(optional):
        fail('missing or unexpected fields: ' + ', '.join(required))


def token(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', value):
        fail('expected an opaque identifier, not a path or command')
    return value


def number(value, lower, upper, *, integer=False):
    if type(value) not in ((int,) if integer else (int, float)) or not lower <= value <= upper:
        fail('numeric setting out of range')
    return value


def read_json(path):
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            fail('duplicate JSON key')
        return result
    return json.loads(Path(path).read_text(encoding='utf-8'), object_pairs_hook=pairs, parse_constant=fail)


def read_catalog(path):
    path = Path(path)
    if path.suffix.lower() != '.json' or not path.is_file() or path.stat().st_size > 1024**2:
        fail('expected a JSON catalog file no larger than 1 MiB')
    return read_json(path)


def display_name(value):
    if (not isinstance(value,str) or not value.strip() or len(value) > 96 or not value.isprintable()
            or any(unicodedata.category(c).startswith('C') for c in value)):
        fail('expected a printable display name of 1–96 characters')


def digest(kind, obj):
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return f'watson.{kind}:sha256:' + hashlib.sha256(raw).hexdigest()


def index(rows, name):
    if not isinstance(rows, list) or not rows:
        fail('expected a nonempty collection')
    result = {token(row[name]): row for row in rows}
    if len(result) != len(rows):
        fail('duplicate ' + name)
    return result


def settings(obj):
    # Data used to identify a configuration, never transformed into CLI arguments.
    if not isinstance(obj, dict):
        fail('expected settings object')
    for key, value in obj.items():
        token(key)
        if isinstance(value, str):
            token(value)
        elif type(value) not in (int, float, bool) or (type(value) is float and not math.isfinite(value)):
            fail('expected finite scalar configuration value')


def resolved_thresholds(prefs):
    defaults = {'minimum_input_tokens': None, 'minimum_decode_tps': 20, 'target_decode_tps': 40, 'maximum_first_token_s': 60}
    overrides = prefs.get('thresholds', {})
    fields(overrides, (), defaults)
    limits = {**defaults, **overrides}
    if limits['minimum_input_tokens'] is not None:
        number(limits['minimum_input_tokens'], 1, 2**24, integer=True)
    number(limits['minimum_decode_tps'], 0.001, 1e6)
    number(limits['target_decode_tps'], limits['minimum_decode_tps'], 1e6)
    number(limits['maximum_first_token_s'], 0.001, 86400)
    return limits


def preferences(obj):
    fields(obj, ('priority_order', 'criteria'), ('thresholds',))
    resolved_thresholds(obj)
    order = obj['priority_order']; criteria = obj['criteria']
    if not isinstance(order, list) or len(order) != len(METRICS) or set(order) != set(METRICS):
        fail('invalid priority order')
    fields(criteria, METRICS)
    if any(v not in ('require', 'prefer', 'ignore') for v in criteria.values()):
        fail('invalid criterion')


BALANCED_PROFILE = 'balanced-stock'
BALANCED_PRESET = 'balanced-stock-8k'
BALANCED_MODEL = 'qwen4-balanced-stock'
COMPACT_PROFILE, COMPACT_PRESET = 'compact-stock', 'compact-stock-managed'
COMPACT_MODEL, COMPACT_BACKEND = 'qwen4-compact-stock', 'compact-loopback'
COMPACT_TOTAL, COMPACT_INPUT, COMPACT_OUTPUT = 195584, 175000, 20000


def managed_compact_catalog(catalog):
    """Append reserved Deck-only rows without changing saved profiles/defaults."""
    profile = dict(profile_id=COMPACT_PROFILE, name='Qwen4 Compact (managed)',
                   default_preset_id=COMPACT_PRESET, preset_ids=[COMPACT_PRESET],
                   preferences=dict(priority_order=['input_context','decode','prefill','vision'],
                                    criteria=dict(input_context='prefer',decode='prefer',prefill='prefer',vision='ignore')))
    preset = dict(preset_id=COMPACT_PRESET, title='Qwen4 Daily',
                  registered_model_ref=COMPACT_MODEL, backend_kind=COMPACT_BACKEND,
                  context_positions=COMPACT_TOTAL, output_ceiling=COMPACT_OUTPUT, vision_mode='cpu',
                  decoding={}, runtime_settings={})
    return {**catalog, 'profiles':[p for p in catalog['profiles'] if p['profile_id']!=COMPACT_PROFILE]+[profile],
            'presets':[p for p in catalog['presets'] if p['preset_id']!=COMPACT_PRESET]+[preset]}


def deck_catalog(catalog):
    """Overlay only the two reserved Balanced rows, without saving any defaults."""
    stock = read_catalog(CATALOG)
    merged = dict(catalog)
    for key, field, ident in (('profiles', 'profile_id', BALANCED_PROFILE),
                              ('presets', 'preset_id', BALANCED_PRESET)):
        canonical = next(row for row in stock[key] if row[field] == ident)
        merged[key] = [row for row in catalog[key] if row[field] != ident] + [canonical]
    return merged


def configuration(row):
    fields(row, ('preset_id', 'title', 'registered_model_ref', 'backend_kind', 'context_positions', 'output_ceiling', 'vision_mode', 'decoding', 'runtime_settings'))
    display_name(row['title'])
    token(row['registered_model_ref'])
    if row['backend_kind'] not in ('strata-native', 'llama.cpp', 'balanced-loopback', COMPACT_BACKEND, POLY_BACKEND) or row['vision_mode'] not in ('off','cpu','gpu'):
        fail('unknown backend or vision placement')
    ctx = number(row['context_positions'], 1, 2**24, integer=True)
    number(row['output_ceiling'], 1, ctx-1, integer=True)
    settings(row['decoding']); settings(row['runtime_settings'])
    if (row['backend_kind'] == POLY_BACKEND or row['registered_model_ref'] == POLY_MODEL or row['preset_id'] == POLY_MODEL) and (
            row['backend_kind'] != POLY_BACKEND or row['registered_model_ref'] != POLY_MODEL or row['preset_id'] != POLY_MODEL
            or (ctx, row['output_ceiling'], row['vision_mode']) != (POLY_CONTEXT, POLY_OUTPUT, 'cpu')
            or row['decoding'] or row['runtime_settings']):
        fail('PolyStrata is limited to the exact Unbound Fast preset')
    if row['backend_kind'] == 'balanced-loopback' and (
            row['registered_model_ref'] != BALANCED_MODEL or (ctx, row['output_ceiling'], row['vision_mode']) != (8192, 256, 'off')
            or row['decoding'] != {'temperature': 0} or row['runtime_settings']):
        fail('Balanced loopback has a fixed 8192-total / 256-output text contract')
    if row['backend_kind'] == COMPACT_BACKEND and (
            row['registered_model_ref'] != COMPACT_MODEL or
            (ctx,row['output_ceiling'],row['vision_mode']) != (COMPACT_TOTAL,COMPACT_OUTPUT,'cpu') or
            row['decoding'] or row['runtime_settings']):
        fail('Compact managed preview has a fixed capacity and route')
    return {k:v for k,v in row.items() if k not in ('preset_id','title')}


def deployment_key(configuration_id, deployment):
    fields(deployment, ('host_id','gpu_id','driver','engine_build','artifact_hashes','effective_settings','platform_revision'))
    for k in ('host_id','gpu_id','driver','engine_build','platform_revision'):
        token(deployment[k])
    hashes = deployment['artifact_hashes']
    if not isinstance(hashes, dict) or not {'engine','weights','tokenizer','template'} <= hashes.keys():
        fail('incomplete deployment digests')
    for k,h in hashes.items():
        token(k)
        if not isinstance(h,str) or not re.fullmatch('[a-f0-9]{64}',h):
            fail('invalid artifact SHA-256')
    settings(deployment['effective_settings'])
    if not deployment['effective_settings']:
        fail('effective settings not recorded')
    return digest('deployment', {'configuration_id':configuration_id,'deployment':deployment})


CLASSIC_PRESET = 'inkling-classic-150k'
CLASSIC_CONTEXTS = (150016, 175104, 200192)
V31_CONTEXTS = range(100096, 150016 + 1, 256)


def classic_contexts(preset_id, config):
    if (preset_id == CLASSIC_PRESET and config.get('registered_model_ref') == 'inkling2-mini-long'
            and config.get('backend_kind') == 'llama.cpp' and config.get('vision_mode') == 'cpu'
            and config.get('context_positions') == CLASSIC_CONTEXTS[0] and config.get('output_ceiling') == 10000
            and config.get('decoding') == {} and config.get('runtime_settings') == {}):
        return CLASSIC_CONTEXTS
    return ()


def editable_contexts(preset_id, config):
    # Stock recipes only. The runtime still validates the installed registry
    # and applies its independent placement/resource gates at load time.
    if (preset_id == 'inkling-long' and config.get('registered_model_ref') == 'inkling2-mini-v31'
            and config.get('backend_kind') == 'llama.cpp' and config.get('vision_mode') == 'cpu'
            and config.get('context_positions') == 150016 and config.get('output_ceiling') == 10000
            and config.get('decoding') == {} and config.get('runtime_settings') == {}):
        return V31_CONTEXTS
    return classic_contexts(preset_id,config)


def preview(catalog, profile_id, preset_id=None, *, repository=None, deployment=None, observations=(), context=None):
    fields(catalog, ('schema_version','profiles','presets'))
    if catalog['schema_version'] != 'watson.profile_catalog/v1':
        fail('unsupported profile catalog')
    profiles = index(catalog['profiles'],'profile_id'); presets = index(catalog['presets'],'preset_id')
    configs = {k:configuration(row) for k,row in presets.items()}
    for row in profiles.values():
        fields(row, ('profile_id','name','default_preset_id','preset_ids','preferences'), ('repository_id',))
        display_name(row['name'])
        if 'repository_id' in row: token(row['repository_id'])
        preferences(row['preferences']); choices=row['preset_ids']
        if not isinstance(choices,list) or len(set(choices))!=len(choices) or not set(choices)<=presets.keys() or row['default_preset_id'] not in choices:
            fail('invalid profile membership or default')
        if POLY_MODEL in choices and (row['profile_id'] != POLY_PROFILE or row['default_preset_id'] == POLY_MODEL):
            fail('Unbound Fast is a nondefault Watson preset only')
    if profile_id not in profiles: fail('unknown operator profile')
    profile=profiles[profile_id]
    if 'repository_id' in profile and repository!=profile['repository_id']:fail('profile is scoped to a different repository')
    selected=profile['default_preset_id'] if preset_id is None else preset_id
    if selected not in profile['preset_ids']:fail('preset not in profile')
    requested = configs[selected]
    if context is not None:
        if type(context) is not int or context not in editable_contexts(selected, requested):
            fail('Unsupported context for this model')
        requested = {**requested, 'context_positions': context}
    cid=digest('configuration',requested)
    key=deployment_key(cid,deployment) if deployment is not None else None
    if deployment is not None:
        required={'ple'} if requested['backend_kind']=='strata-native' else set()
        if requested['vision_mode']!='off':required.add('vision')
        if required-deployment['artifact_hashes'].keys():fail('missing required side-file digest')
    matches=[]
    for o in observations:
        if key is not None and o.get('deployment_key')==key and o.get('schema_version')=='watson.trial_observation/v1':
            # Recheck content identity; this detects accidental mutation, not issuer forgery.
            if o.get('observation_id')!=digest('observation',{k:v for k,v in o.items() if k!='observation_id'}):fail('observation content changed')
            matches.append(o)
    return {'schema_version':'watson.profile_preview/v1','profile_id':profile_id,'preset_id':selected,
            'selection':'default' if preset_id is None else 'explicit','configuration_id':cid,'requested_configuration':requested,
            'preferences':profile['preferences'],'deployment_key':key,'observations':matches,
            'fit_status':'historical_only' if matches else 'unknown','admission_status':'not_requested'}


def observation(selection, *, workload_id, source_sha256, actual_input, actual_output, correct, min_ram_mib, min_vram_mib, prefill_tps, decode_tps, first_token_s, stop_reason):
    if not selection['deployment_key']:fail('deployment required for attributable observation')
    token(workload_id);token(stop_reason)
    if not re.fullmatch('[a-f0-9]{64}',source_sha256) or type(correct) is not bool:fail('invalid source or correctness')
    cfg=selection['requested_configuration'];number(actual_input,1,cfg['context_positions'],integer=True);number(actual_output,0,cfg['output_ceiling'],integer=True)
    if actual_input+actual_output>cfg['context_positions']:fail('observed tokens exceed allocation')
    values=dict(min_ram_mib=min_ram_mib,min_vram_mib=min_vram_mib,prefill_tps=prefill_tps,decode_tps=decode_tps,first_token_s=first_token_s)
    for name,value in values.items():
        if value is None and name in ('prefill_tps','decode_tps','first_token_s'):
            continue  # Some completed requests have no first token or no measurable decode interval.
        number(value,0,1e12)
    record={'schema_version':'watson.trial_observation/v1','deployment_key':selection['deployment_key'],'workload_id':workload_id,'source_sha256':source_sha256,'actual_input':actual_input,'actual_output':actual_output,'correct':correct,'stop_reason':stop_reason,**values}
    return {**record,'observation_id':digest('observation',record)}


def main():
    cli=argparse.ArgumentParser(description='Preview a civilian operator profile. No GPU or provider access.')
    cli.add_argument('profile',nargs='?',default='watson');cli.add_argument('--preset');cli.add_argument('--repository')
    source=cli.add_mutually_exclusive_group()
    source.add_argument('--catalog',type=Path);source.add_argument('--personal-runtime',type=Path)
    args=cli.parse_args()
    try:
        from .civilian_personal import PersonalCatalog
        path = PersonalCatalog.for_runtime(args.personal_runtime).latest() if args.personal_runtime else (args.catalog or CATALOG)
        result=preview(read_catalog(path),args.profile,args.preset,repository=args.repository)
    except (ValueError,TypeError,KeyError,OSError) as exc:cli.exit(2,f'Cannot preview: {exc}\n')
    print(json.dumps(result,indent=2,allow_nan=False))

if __name__=='__main__':main()

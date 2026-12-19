"""Diagnostic paired comparison only. Caller binds process/pack and experiment settings."""
from decimal import Decimal
import math
import re

from .civilian_admission import EARLY_ABORT

_CASES = ('arithmetic', 'schedule', 'plain', 'recall-512', 'recall-2048', 'recall-7168', 'copy')
_FIXED = ('case', 'repeat', 'prompt_sha256', 'expected_sha256', 'actual_input', 'fresh_input', 'reused_input', 'template_input')
_CLOCKS = ('first_token_s', 'wall_s', 'prefill_ms', 'decode_ms', 'prefill_tps', 'decode_tps')
_FIELDS = set(_FIXED + _CLOCKS + ('workload', 'context', 'output_ceiling', 'actual_output', 'answer_sha256', 'correct', 'passed', 'finish', 'guard_samples_cumulative', 'min_ram_mib', 'min_vram_mib'))
# Fail closed on extra metadata unless it is explicitly understood. Do not compare run-specific IDs as model identity.
_IDENTITY = {'tier', 'model_id', 'pack', 'engine', 'model', 'identity', 'pack_sha256', 'engine_sha256', 'model_sha256', 'artifact_sha256', 'tokenizer_sha256', 'template_sha256'}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _valid_metric(x):
    return type(x) in (float, int) and 0 < x <= 10**12 and math.isfinite(x)


def _validate(rows):
    _require(isinstance(rows, list) and len(rows) == 7, 'incomplete_case_set')
    for case, r in zip(_CASES, rows):
        _require(isinstance(r, dict) and _FIELDS <= r.keys(), 'missing_fields')
        _require(r.keys() <= _FIELDS | _IDENTITY, 'unrecognized_metadata')
        _require(r['case'] == case, 'case_order_or_duplicate')
        _require(r['workload'] == 'civilian-text-stress-v1' and type(r['repeat']) is int and r['repeat'] in (0, 1), 'fixture_identity')
        for k in ('context','output_ceiling','template_input','actual_input','actual_output','fresh_input','reused_input','guard_samples_cumulative'):
            _require(type(r[k]) is int, 'invalid_count')
        _require((r['context'],r['output_ceiling']) == (8192,256) and 0 <= r['actual_output'] <= 256, 'context_or_cap')
        _require(0 < r['actual_input'] == r['template_input'] <= 8192-256-32 and 0 <= r['fresh_input'] <= r['actual_input'] and r['reused_input'] == r['actual_input']-r['fresh_input'], 'input_accounting')
        if case.startswith('recall-'):
            _require(r['actual_input'] == int(case[7:]), 'recall_depth')
        for k in ('prompt_sha256','expected_sha256','answer_sha256'):
            _require(isinstance(r[k],str) and re.fullmatch('[a-f0-9]{64}',r[k]), 'invalid_digest')
        _require(r['finish'] in ('eos','stop','length'), 'unknown_finish')
        exact = r['answer_sha256'] == r['expected_sha256']
        _require(r['correct'] is exact and r['passed'] is (exact and r['actual_output'] > 0 and r['finish'] != 'length'), 'inconsistent_score')
        _require(all(_valid_metric(r[k]) for k in _CLOCKS), 'invalid_timing')
        _require(r['guard_samples_cumulative'] > 0 and all(_valid_metric(r[k]) and r[k] > floor for k,floor in zip(('min_ram_mib','min_vram_mib'), EARLY_ABORT)), 'memory_evidence')
        for k in r.keys() & _IDENTITY:
            _require(isinstance(r[k],str) and bool(r[k].strip()), 'invalid_identity')


def compare_rows(baseline, challenger):
    """Unknown columns require explicit caller normalization, never silent dropping of identity."""
    try:
        _validate(baseline); _validate(challenger)
        first = baseline[0]
        for r in baseline + challenger:
            _require(r['repeat'] == first['repeat'] and {k:r[k] for k in r.keys() & _IDENTITY} == {k:first[k] for k in first.keys() & _IDENTITY}, 'mixed_identity')
        for a,b in zip(baseline, challenger):
            _require(all(a[k] == b[k] for k in _FIXED), 'unmatched_pair')
    except ValueError as exc:
        return {'ruling':'insufficient_evidence','reasons':[str(exc)]}
    a,b = baseline[-1],challenger[-1]
    reasons = []
    if any(x['passed'] and not y['passed'] for x,y in zip(baseline,challenger)): reasons.append('lost_pass')
    if not (a['passed'] and b['passed'] and a['actual_output'] == b['actual_output']): reasons.append('copy_not_matched')
    def d(x): return Decimal(str(x))
    if d(b['decode_tps']) < d(a['decode_tps'])*Decimal('1.05'): reasons.append('copy_gain_below_5pct')
    if d(challenger[-2]['first_token_s']) > d(baseline[-2]['first_token_s'])*Decimal('1.10'): reasons.append('deep_ttft_regression')
    return {'ruling':'retain_baseline' if reasons else 'provisional','repeat':baseline[0]['repeat'],'reasons':reasons}

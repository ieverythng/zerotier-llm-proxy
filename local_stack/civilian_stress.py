"""Fixed civilian text fixtures. Caller owns the native process and its watchdog."""
import hashlib
import re

from .civilian_admission import EARLY_ABORT
from .civilian_onboarding import make_probe
from .civilian_tier_trial import _checkpoint, _reduce


def _cases(count, repeat):
    n = 12 + repeat * 5
    yield 'arithmetic', f'A library receives {n} boxes of six books and lends nine books. How many remain? Reply with the integer only.', str(6*n-9)
    minute = 10 + repeat * 15
    yield 'schedule', f'A reading starts at 14:{minute:02d} and lasts 55 minutes. Give the end time only, in HH:MM.', f'15:{minute-5:02d}'
    color = ('amber', 'violet')[repeat]
    yield 'plain', f'The basket is green; the shelf is {color}. Give only the shelf color.', color
    for depth in (512, 2048, 7168):
        # Fit the variant actually submitted, including its altered ticket and filler.
        def variant(text):
            if not repeat:
                return text
            ticket = 'BIN-' + hashlib.sha256(f'validation:{depth}'.encode()).hexdigest()[:8].upper()
            return re.sub(r'LOT-[0-9A-F]{8}', ticket, text).replace(' oat', ' rice').replace(' flour', ' sugar')
        probe = make_probe(depth, lambda text: count(variant(text)))
        yield f'recall-{depth}', variant(probe.text), variant(probe.expected)
    items = ('paper', 'ribbon', 'chalk', 'paint') if not repeat else ('pencils', 'erasers', 'cards', 'tape')
    notice = ' '.join(f'On shelf {i} there are {i+n} boxes of {items[(i-1)%4]}.' for i in range(1, 13))
    yield 'copy', 'Copy the entire inventory exactly, without a heading or extra text.\n\n' + notice, notice


def run_stress(engine, sample, emit, *, repeat=0):
    """Emit one sanitized observation per completed case, never launch or retry."""
    if type(repeat) is not int or repeat not in (0, 1):
        raise ValueError('Unknown stress fixture set.')
    if engine.context != 8192 or engine.vision is not False:
        raise ValueError('Stress requires an 8192-position text-only instance.')
    process, guard = engine.process, engine.guard
    def check():
        observation = _checkpoint(engine, sample, process, guard)
        if observation[1] < EARLY_ABORT[0] or observation[2] < EARLY_ABORT[1]:
            raise RuntimeError('Stress cumulative memory minimum below guard.')
        return observation
    def count(text):
        return len(engine.prompt.ids(text, thinking=False))
    for case, prompt, expected in _cases(count, repeat):
        template = count(prompt)
        if not 0 < template <= 8192-256-32:
            raise ValueError('Fixture does not fit the pinned budget.')
        before = check()
        try:
            result = engine.infer(prompt, cap=256, timeout=180, thinking=False)
        finally:
            after = check()
        finish = result.get('finish')
        if finish not in ('stop', 'eos', 'length'):
            raise RuntimeError('Unexpected native terminal state.')
        if type(result.get('prompt_ids')) is not int or result['prompt_ids'] != template:
            raise ValueError('Engine tokenizer count changed.')
        row = _reduce(case, prompt, expected, result, 8192, before, after)
        passed = row['correct'] and finish != 'length' and row['actual_output'] > 0 and template == row['actual_input']
        emit(dict(row, workload='civilian-text-stress-v1', repeat=repeat, context=8192,
                  template_input=template, finish=finish, passed=passed))

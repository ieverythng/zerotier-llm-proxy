"""Deterministic depth fixture for the stock native tokenizer.

Repetitive padding isolates token depth and seal retrieval; it is not a
representative long-document workload or a general context-quality benchmark.
"""

from hashlib import sha256

from balanced_warm_trial import CASES

CONTEXTS = (16384, 32768, 65536, 81920, 100352, 150528)
_EXACT = {81920: 80000, 100352: 100000, 150528: 150000}
RESERVE = 256 + 32
NOTICE = next(expected for name, _, expected in CASES if name == 'notice')
_SUFFIX = (
    '\n\nReturn the three archive seals in label order, on separate lines using the exact format '
    '"A: code", "B: code", and "C: code". Then leave one blank line and copy the notice below '
    'verbatim. Do not output quotation marks, headings, or any other text.\n\n' + NOTICE
)
_FILL = ' pebble'


def _build(n, seals):
    a, b, c = n//10, n//2, 9*n//10
    body = ['Archive inventory; only lines explicitly labeled as archive seals contain codes.']
    body.extend((_FILL*a, '\nArchive seal A: ', seals[0], '\n', _FILL*(b-a),
                 '\nArchive seal B: ', seals[1], '\n', _FILL*(c-b),
                 '\nArchive seal C: ', seals[2], '\n', _FILL*(n-c), _SUFFIX))
    return ''.join(body)


def make_fixture(prompt, target):
    """Return (text, exact answer, templated input count, zero-based seal offsets).

    Offsets map labels A/B/C to the first token affected by each code, accounting
    for a token that may straddle the preceding separator. No inference runs.
    """
    if type(target) is not int or target not in CONTEXTS:
        raise ValueError('Select a supported native context allocation.')
    limit = target - RESERVE
    goal = _EXACT.get(target, limit)
    upper = min(limit, goal if target in (81920, 150528) else goal+4)
    seals = tuple('SEAL-'+sha256(f'watson-depth-v1/{target}/{label}'.encode()).hexdigest()[:12].upper()
                  for label in 'ABC')

    def ids(text):
        return prompt.ids(text, thinking=False)

    base = len(ids(_build(0, seals)))
    scale = (len(ids(_build(256, seals))) - base)/256
    if not 0.125 <= scale <= 16:
        raise ValueError('Unexpected filler tokenization.')
    n = max(0, round((goal-base)/scale))
    for _ in range(8):
        if not 0 <= n <= 200000:
            raise ValueError('Fixture filler count exceeds its bound.')
        text = _build(n, seals)
        wire = ids(text)
        count = len(wire)
        if goal-4 <= count <= upper:
            break
        difference = goal-count
        step = round(difference/scale)
        n += step or (1 if difference>0 else -1)
    else:
        raise ValueError('Could not fit the fixture within the reserved native envelope.')
    if not goal-4 <= count <= upper:
        raise ValueError('Could not fit the fixture within the reserved native envelope.')
    if target in _EXACT and count!=goal:
        # The filler can span several tokenizer pieces. Fit the last handful by
        # tokenizing the actual final template, not by estimating from bytes.
        for extra in range(1,20):
            adjusted=text.replace('Archive inventory;', 'Log '*extra+'Archive inventory;',1)
            ids_adjusted=ids(adjusted)
            if len(ids_adjusted)==goal:
                text,wire,count=adjusted,ids_adjusted,goal
                break
        else: raise ValueError(f'Could not construct exactly {goal:,} fresh template tokens.')
    positions = {}
    for label, seal in zip('ABC', seals):
        prefix = ids(text[:text.index(seal)])
        positions[label] = next((i for i,(before,after) in enumerate(zip(prefix,wire)) if before!=after),len(prefix))
    if any(abs(positions[k]/count-f)>0.02 for k,f in zip('ABC',(0.1,0.5,0.9))):
        raise ValueError('Seal positions did not land near the intended depths.')
    expected = '\n'.join(f'{label}: {seal}' for label,seal in zip('ABC',seals)) + '\n\n' + NOTICE
    return text,expected,count,positions

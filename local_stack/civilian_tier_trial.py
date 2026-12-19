"""Fixed, text-only comparison of caller-owned native engine instances."""

import hashlib

from .civilian_admission import require_memory

_CAP = 256
_TIMEOUT = 120
_COPY = (
    "The library opens at nine on Saturday. A volunteer will place a blue tray near the entrance "
    "for returned books and a green basket beside the desk for donated puzzles. Visitors can join "
    "a short tour at ten or sit by the windows to read. The children's room will host a paper "
    "craft workshop after lunch. Please leave the large tables clear until the workshop ends, "
    "and put any spare scissors back in the labeled drawer. At four, the librarian will count "
    "the returned books and carry the donations to the small meeting room. The evening group "
    "will bring its own supplies and lock the side door before leaving. A printed copy of the "
    "next week's schedule will be available at the desk."
)
_CASES = (
    ("ticket", "What is the ticket code on the library pickup slip marked MAPLE-472? Reply with only the exact code.", "MAPLE-472"),
    ("copy", "What is the exact text of the library notice below? Copy only the text after the blank line. Do not add a title, quotes, or formatting.\n\n" + _COPY, _COPY),
)


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _number(value, low=0, high=10**12, *, integer=False):
    types = (int,) if integer else (int, float)
    if type(value) not in types or not low <= value <= high:
        raise ValueError("Invalid native tier measurement.")
    return value


def _checkpoint(engine, sample, process, guard):
    physical = sample()
    require_memory(physical)
    if engine.process is not process or engine.guard is not guard or process.poll() is not None:
        raise RuntimeError("Native tier owner not alive or changed.")
    count, ram, vram, fault = guard.summary()
    if fault:
        raise RuntimeError("Native tier watchdog reported a fault.")
    return (
        _number(count, 1, integer=True),
        min(_number(ram), physical["ram_mib"]),
        min(_number(vram), physical["vram_mib"]),
    )


def _reduce(case, prompt, expected, result, context, before, after):
    total = _number(result.get("prompt_actual"), 1, context - _CAP, integer=True)
    reused = _number(result.get("reused"), 0, total, integer=True)
    output = _number(result.get("completion"), 0, _CAP, integer=True)
    text = result.get("text")
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError("Invalid native tier response.")
    answer_hash, expected_hash = _hash(text), _hash(expected)
    row = {
        "case": case, "prompt_sha256": _hash(prompt), "expected_sha256": expected_hash,
        "answer_sha256": answer_hash, "correct": answer_hash == expected_hash,
        "actual_input": total, "fresh_input": total - reused, "reused_input": reused,
        "actual_output": output, "output_ceiling": _CAP,
        "guard_samples_cumulative": after[0],
        "min_ram_mib": min(before[1], after[1]), "min_vram_mib": min(before[2], after[2]),
    }
    for key in ("first_token_s", "prefill_tps", "decode_tps"):
        value = result.get(key)
        row[key] = None if value is None else _number(value)
    for key in ("wall_s", "prefill_ms", "decode_ms"):
        row[key] = _number(result.get(key))
    return row


def run_tier(engine, sample):
    """Run once per case on an already-owned, cold engine; never launch or reset it.

    Case two can reuse a prefix from case one. Keep native counters and timings
    separate from exact-byte scoring. Guard minima are session-cumulative.
    Caller owns pack identity, coldness, lifecycle, and cross-tier comparisons.
    """
    process, guard = engine.process, engine.guard
    context = _number(engine.context, _CAP + 1, integer=True)
    rows = []
    for case, prompt, expected in _CASES:
        before = _checkpoint(engine, sample, process, guard)
        try:
            result = engine.infer(prompt, cap=_CAP, timeout=_TIMEOUT, thinking=False)
        finally:
            after = _checkpoint(engine, sample, process, guard)
        rows.append(_reduce(case, prompt, expected, result, context, before, after))
    return {"workload": "watson.civilian_stock_tier_text.v1", "cases": rows}

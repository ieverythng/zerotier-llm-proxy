"""Display-only chart projection; live labels still use ResourceHistory directly."""

from datetime import datetime, timezone
from math import expm1, isfinite

from .resource_history import METRICS, ResourceHistory

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_TAU_SECONDS = {"cpu": 0.6, "gpu": 0.6, "ram": 0.25, "vram": 0.25}


def _timestamp_us(value: datetime) -> int:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Chart timestamps must be timezone aware.")
    delta = value - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def project_series(
    history: ResourceHistory, metric: str, columns: int, now: datetime, *,
    mode: str = "smooth", used_gib: bool = False, hold: bool = False, connect: bool = False,
) -> tuple[float | None, ...]:
    """Project into UTC-anchored buckets, including the current partial bucket.

    Use identical coordinates in both modes. Raw picks the latest observation
    in each bucket; smooth applies a sample-time EMA before the same reduction.
    An explicit gap blanks its bucket (or the previous one at an adjacent
    discontinuity). Optional linear connections or holds bridge only fresh,
    same-source, same-segment observations. Neither extends past the last sample
    or crosses explicit missing data. Interior values are drawing coordinates,
    not measurements, live meters, or guard inputs.
    """
    if metric not in (("ram", "vram") if used_gib else METRICS) or type(columns) is not int or columns < 1:
        raise ValueError("Choose a known metric and positive chart width.")
    if mode not in ("smooth", "raw"):
        raise ValueError("Choose smooth or raw chart mode.")
    if hold and connect:
        raise ValueError("Choose either step holds or linear connections.")
    window_us = round(history.window_seconds * 1_000_000)
    if window_us <= 0:
        raise ValueError("Chart window must be positive.")
    now_us = _timestamp_us(now)
    first_bucket = now_us * columns // window_us - columns + 1
    cells: list[float | None] = [None] * columns
    blocked: set[int] = set()
    previous_stamp = previous_segment = previous_source = previous_index = None
    filtered = None
    for sample in history.samples:
        stamp = _timestamp_us(sample.timestamp)
        if stamp > now_us:
            break
        index = stamp * columns // window_us - first_bucket
        value = (sample.used_gib if used_gib else sample.percentages).get(metric)
        elapsed = (stamp - previous_stamp) / 1_000_000 if previous_stamp is not None else 0
        contiguous = (filtered is not None and 0 < elapsed <= history.fresh_seconds
                      and sample.segment == previous_segment and sample.source == previous_source)
        if value is None or not isfinite(value):
            value = None
            if 0 <= index < columns:
                blocked.add(index)
        elif not contiguous and previous_index is not None and 0 <= previous_index < columns and index <= previous_index + 1:
            blocked.add(previous_index)
            cells[previous_index] = None
        if value is None or mode == "raw" or not contiguous:
            next_value = value
        else:
            alpha = -expm1(-elapsed / _TAU_SECONDS[metric])
            next_value = filtered + alpha * (value - filtered)
        if 0 <= index < columns:
            if (hold or connect) and contiguous and next_value is not None and previous_index not in blocked:
                for x in range(max(0, previous_index + 1), index):
                    if connect:
                        fraction = (x - previous_index) / (index - previous_index)
                        cells[x] = filtered + fraction * (next_value - filtered)
                    else:
                        cells[x] = filtered
            cells[index] = None if index in blocked else next_value
        previous_stamp, previous_segment, previous_source = stamp, sample.segment, sample.source
        previous_index, filtered = index, next_value
    return tuple(cells)

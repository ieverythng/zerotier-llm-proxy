"""Bounded, process-local pageable RAM ballast for the isolated Compact trial."""

import ctypes
import math
import mmap
import sys
import time


LOW_MIB, HIGH_MIB = 7200, 7350
AIM_MIB = 7325
CAP_MIB, STEP_MIB = 2048, 32
_MIB = 1 << 20
_MAX_AGE_S = 2
_SENTINELS_PER_BLOCK = 5
_now = time.time


def _nonnegative_finite(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _allocate_pages(size):
    # Anonymous, pagefile-backed on Windows; no pinning, file I/O, or OS tuning.
    block = mmap.mmap(-1, size, access=mmap.ACCESS_WRITE)
    try:
        for offset in range(0, size, mmap.PAGESIZE):
            block[offset] = 0xA5  # Fault in every page; reserve/commit alone is not ballast.
    except BaseException:
        block.close()
        raise
    return block


def _sentinel_pages(block, size):
    # Getting the buffer address does not read or fault in the sampled pages.
    base = ctypes.addressof(ctypes.c_ubyte.from_buffer(block))
    page = mmap.PAGESIZE
    last = (size - 1) // page
    count = min(last + 1, _SENTINELS_PER_BLOCK)
    return [base + (i * last // max(1, count - 1)) * page for i in range(count)]


class _WorkingSetEntry(ctypes.Structure):
    _fields_ = [('address', ctypes.c_void_p), ('attributes', ctypes.c_size_t)]


def _query_resident_pages(addresses):
    if sys.platform != 'win32':
        return None
    try:
        kernel = ctypes.WinDLL('kernel32.dll', winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        query = kernel.K32QueryWorkingSetEx
        current_process = kernel.GetCurrentProcess
    except (AttributeError, OSError):
        return None
    current_process.argtypes = []
    current_process.restype = ctypes.c_void_p
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WorkingSetEntry), ctypes.c_uint32]
    query.restype = ctypes.c_int32
    entries = (_WorkingSetEntry * len(addresses))()
    for entry, address in zip(entries, addresses):
        entry.address = address
    if not query(current_process(), entries, ctypes.sizeof(entries)):
        raise OSError('Working-set query failed.')
    # PSAPI_WORKING_SET_EX_BLOCK.Valid, not the shared or locked flag.
    return sum(bool(entry.attributes & 1) for entry in entries)


class Ballast:
    """One-shot shaper. The caller must hold the canonical supervisor lock.

    ``sample_fn`` returns a fresh ``{at, ram_mib, vram_mib}`` sample with an
    epoch timestamp. Call ``close()`` in the caller's finally block. Ballast
    remains pageable: residency is sampled evidence, not a pressure guarantee.
    """

    def __init__(self, sample_fn, *, min_vram_mib):
        if not callable(sample_fn) or not _nonnegative_finite(min_vram_mib) or min_vram_mib == 0:
            raise ValueError('Ballast requires a sampler and positive VRAM floor.')
        self._sample_fn = sample_fn
        self._min_vram_mib = min_vram_mib
        self._blocks = []
        self._last_at = None
        self._shaped = False
        self._closed = False

    def _fresh_sample(self):
        try:
            sample = self._sample_fn()
        except Exception:
            raise RuntimeError('Ballast memory sampling failed.') from None
        if not isinstance(sample, dict):
            raise RuntimeError('Invalid ballast memory sample.')
        at, ram, vram = (sample.get(key) for key in ('at', 'ram_mib', 'vram_mib'))
        if not all(_nonnegative_finite(value) for value in (at, ram, vram)):
            raise RuntimeError('Invalid ballast memory sample.')
        if not 0 <= _now() - at <= _MAX_AGE_S or (self._last_at is not None and at <= self._last_at):
            raise RuntimeError('Stale ballast memory sample.')
        if ram < LOW_MIB or vram < self._min_vram_mib:
            raise RuntimeError('Insufficient memory headroom for ballast.')
        self._last_at = at
        return dict(at=at, ram_mib=ram, vram_mib=vram)

    def shape(self) -> dict:
        """Hold ballast and return the final measured in-band sample, or release and raise."""
        if self._closed or self._shaped:
            raise RuntimeError('Ballast shaping is one-shot.')
        complete = False
        try:
            observed = self._fresh_sample()
            budget = math.floor(min(CAP_MIB, observed['ram_mib'] - LOW_MIB))
            while observed['ram_mib'] > HIGH_MIB:
                ram = observed['ram_mib']
                if budget < math.ceil(ram - HIGH_MIB):
                    raise RuntimeError('Ballast cannot reach the trial window within its cap.')
                step = min(STEP_MIB, budget, math.floor(ram - AIM_MIB))
                try:
                    block = _allocate_pages(step * _MIB)
                except (MemoryError, OSError, ValueError):
                    raise RuntimeError('Ballast page allocation failed.') from None
                try:
                    self._blocks.append((block, step))
                except BaseException:
                    block.close()
                    raise
                budget -= step
                # The post-step observation is mandatory, including for the final
                # step, and is the preflight for any immediately following step.
                observed = self._fresh_sample()
            self._shaped = complete = True
            return observed
        finally:
            if not complete:
                self.close()

    def verify(self) -> dict:
        """Query untouched held pages; only unanimous sampled residency verifies."""
        evidence = dict(supported=False, verified=False, allocated_mib=sum(mib for _, mib in self._blocks),
                        sampled_pages=0, resident_pages=0)
        if not self._shaped or self._closed or not self._blocks:
            return evidence
        try:
            addresses = [address for block, mib in self._blocks for address in _sentinel_pages(block, mib * _MIB)]
            count = len(addresses)
            if not count or len(set(addresses)) != count:
                return evidence
            evidence['sampled_pages'] = count
            resident = _query_resident_pages(addresses)
        except Exception:
            return evidence
        if type(resident) is int and 0 <= resident <= count:
            evidence.update(supported=True, verified=resident == count, resident_pages=resident)
        return evidence

    def close(self):
        """Release all held mappings, even when one close fails; safe to call again."""
        self._closed = True
        blocks, self._blocks = self._blocks, []
        for block, mib in reversed(blocks):
            try:
                block.close()
            except BaseException:
                self._blocks.append((block, mib))  # Keep a failed mapping available for retry.
                # Continue releasing the remaining mappings before reporting failure.
        if self._blocks:
            raise RuntimeError('Ballast page release failed.')

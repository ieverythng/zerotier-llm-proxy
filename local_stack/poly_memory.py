"""Read-only, exact-PID Windows WDDM process-memory evidence.

GPU Process Memory Shared Usage and Dedicated Usage are sampled in bytes via one
PDH query using English counter APIs (no localized-name guesses). Missing/invalid
samples are None, never fabricated zeros. These are WDDM process allocations,
not proof of PCIe paging, physical residency, or absence of transient spills.
The caller must bind pid to the owned worker's creation/executable identity.
"""
from __future__ import annotations

import ctypes
from pathlib import Path
from datetime import datetime, timezone
import os
import math
import re
import threading
import time
from copy import deepcopy


METRICS = {
    'shared': r'\GPU Process Memory(*)\Shared Usage',
    'dedicated': r'\GPU Process Memory(*)\Dedicated Usage',
    # Deliberately not substituted with adapter-global Non Local Usage.
    'non_local': r'\GPU Process Memory(*)\Non Local Usage',
}
VALID_STATUSES = {0, 1}  # PDH_CSTATUS_VALID_DATA / PDH_CSTATUS_NEW_DATA
PDH_MORE_DATA = 0x800007D2
PDH_FMT_LARGE_NOSCALE = 0x00000400 | 0x00001000
PID_INSTANCE = re.compile(r'^pid_(\d+)_')


def _code(value):
    return int(value) & 0xFFFFFFFF


class _FmtUnion(ctypes.Union):
    _fields_ = [('largeValue', ctypes.c_int64), ('doubleValue', ctypes.c_double)]


class _FmtValue(ctypes.Structure):
    _fields_ = [('CStatus', ctypes.c_uint32), ('value', _FmtUnion)]


class _FmtItem(ctypes.Structure):
    _fields_ = [('szName', ctypes.c_wchar_p), ('FmtValue', _FmtValue)]


class PdhQuery:
    """One DLL, one query, at most the explicitly requested counter handles."""
    def __init__(self, metrics):
        if os.name != 'nt':
            raise OSError('windows_only')
        self.dll = ctypes.WinDLL('pdh.dll', use_last_error=True)
        self.query = ctypes.c_void_p()
        self.handles = {}
        self.errors = {}
        self.closed = False
        dll = self.dll
        dll.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        dll.PdhOpenQueryW.restype = ctypes.c_int32
        dll.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        dll.PdhAddEnglishCounterW.restype = ctypes.c_int32
        dll.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        dll.PdhCollectQueryData.restype = ctypes.c_int32
        dll.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        dll.PdhGetFormattedCounterArrayW.restype = ctypes.c_int32
        dll.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        dll.PdhCloseQuery.restype = ctypes.c_int32
        status = _code(dll.PdhOpenQueryW(None, 0, ctypes.byref(self.query)))
        if status:
            raise OSError(f'pdh_open_0x{status:08x}')
        try:
            for metric in metrics:
                handle = ctypes.c_void_p()
                status = _code(dll.PdhAddEnglishCounterW(self.query, METRICS[metric], 0, ctypes.byref(handle)))
                if status:
                    self.errors[metric] = f'pdh_counter_0x{status:08x}'
                else:
                    self.handles[metric] = handle
        except Exception:
            self.close()
            raise

    def collect(self):
        if self.closed:
            raise OSError('query_closed')
        status = _code(self.dll.PdhCollectQueryData(self.query))
        if status:
            raise OSError(f'pdh_collect_0x{status:08x}')
        result = {}
        for metric, handle in self.handles.items():
            size, count = ctypes.c_uint32(), ctypes.c_uint32()
            status = _code(self.dll.PdhGetFormattedCounterArrayW(handle, PDH_FMT_LARGE_NOSCALE, ctypes.byref(size), ctypes.byref(count), None))
            if status not in (0, PDH_MORE_DATA) or not 0 < size.value <= 16 * 1024 * 1024:
                result[metric] = None
                continue
            buffer = ctypes.create_string_buffer(size.value)
            status = _code(self.dll.PdhGetFormattedCounterArrayW(handle, PDH_FMT_LARGE_NOSCALE, ctypes.byref(size), ctypes.byref(count), buffer))
            if status or count.value * ctypes.sizeof(_FmtItem) > size.value:
                result[metric] = None
                continue
            items = ctypes.cast(buffer, ctypes.POINTER(_FmtItem))
            result[metric] = [(items[index].szName or '', int(items[index].FmtValue.CStatus), int(items[index].FmtValue.value.largeValue)) for index in range(count.value)]
        return result

    def close(self):
        if not self.closed:
            self.closed = True
            if self.query:
                self.dll.PdhCloseQuery(self.query)
                self.query = ctypes.c_void_p()


def aggregate_pid(pid, metric, entries):
    """Sum exact PID instances across adapters; never conflate pid_12 with pid_123."""
    if metric not in METRICS or not isinstance(entries, (list, tuple)):
        return {'status': 'unavailable', 'bytes': None, 'mib': None, 'instance_count': 0, 'reason': 'counter_unavailable'}
    matching, seen = [], set()
    for entry in entries:
        if not isinstance(entry, (list, tuple)) or len(entry) != 3 or not isinstance(entry[0], str):
            continue
        name, status, value = entry
        match = PID_INSTANCE.match(name)
        if not match or int(match[1]) != pid:
            continue
        if name in seen or type(status) is not int or status not in VALID_STATUSES or type(value) is not int or not 0 <= value <= 0x7FFFFFFFFFFFFFFF:
            return {'status': 'unavailable', 'bytes': None, 'mib': None, 'instance_count': len(matching), 'reason': 'invalid_or_duplicate_instance'}
        seen.add(name)
        matching.append(value)
    if not matching:
        return {'status': 'unavailable', 'bytes': None, 'mib': None, 'instance_count': 0, 'reason': 'pid_instance_unavailable'}
    total = sum(matching)
    return {'status': 'available', 'bytes': total, 'mib': round(total / (1024 ** 2), 6), 'instance_count': len(matching), 'reason': None}


class WddmProcessMemory:
    """Nonblocking cached gauge sampling; call once per guard tick (>=1 second).

    identity_check, when supplied, must verify the recorded worker PID's creation
    and executable identity. It is checked before and after collecting PDH data.
    No identity check means pid-only evidence, explicitly labelled in the result.
    """
    def __init__(self, pid, interval=1.0, *, include_non_local=False, identity_check=None, query_factory=PdhQuery, clock=time.monotonic, utc=None):
        if type(pid) is not int or not 0 < pid <= 0xFFFFFFFF:
            raise ValueError('pid must be a positive Windows DWORD process id')
        if type(interval) not in (int, float) or not math.isfinite(interval) or interval < 1:
            raise ValueError('PDH sampling interval must be at least one second')
        self.pid, self.interval = pid, float(interval)
        self.metrics = ('shared', 'dedicated', 'non_local') if include_non_local else ('shared', 'dedicated')
        self.identity_check, self.clock = identity_check, clock
        self.utc = utc or (lambda: datetime.now(timezone.utc).isoformat())
        self.lock = threading.Lock()
        self.query = None
        self.last = None
        self.last_at = None
        self.closed = False
        self.error = None
        try:
            self.query = query_factory(self.metrics)
        except Exception:
            self.error = 'windows_counter_query_unavailable'

    def _unavailable(self, reason):
        return {'pid': self.pid, 'status': 'unavailable', 'source': 'windows_pdh_gpu_process_memory', 'sampled_at': self.utc(), 'identity_verified': False, 'shared_bytes': None, 'shared_mib': None, 'dedicated_bytes': None, 'dedicated_mib': None, 'non_local_bytes': None, 'non_local_mib': None, 'metrics': {}, 'reason': reason}

    def sample(self):
        with self.lock:
            now = self.clock()
            if self.closed:
                return {**self._unavailable('query_closed'), 'cached': False, 'age_seconds': 0.0}
            if self.identity_check is not None:
                try:
                    owned = self.identity_check()
                except Exception:
                    owned = False
                if not owned:
                    self.last = self._unavailable('worker_identity_changed')
                    self.last_at = now
                    return {**deepcopy(self.last), 'cached': False, 'age_seconds': 0.0}
            if self.last is not None and self.last_at is not None and now - self.last_at < self.interval:
                return {**deepcopy(self.last), 'cached': True, 'age_seconds': round(max(0, now - self.last_at), 3)}
            if self.closed or self.query is None:
                result = self._unavailable('query_closed' if self.closed else self.error)
            else:
                try:
                    if self.identity_check is not None and not self.identity_check():
                        raise ValueError('worker_identity_changed')
                    raw = self.query.collect()
                    if self.identity_check is not None and not self.identity_check():
                        raise ValueError('worker_identity_changed')
                    readings = {metric: aggregate_pid(self.pid, metric, raw.get(metric)) for metric in self.metrics}
                    valid = all(readings[metric]['status'] == 'available' for metric in ('shared', 'dedicated'))
                    result = self._unavailable(None if valid else 'required_process_counter_unavailable')
                    result.update(status='available' if valid else 'unavailable', identity_verified=self.identity_check is not None, metrics=readings)
                    for metric, reading in readings.items():
                        result[metric + '_bytes'] = reading['bytes']
                        result[metric + '_mib'] = reading['mib']
                except Exception:
                    result = self._unavailable('worker_identity_or_counter_sample_unavailable')
            self.last, self.last_at = result, now
            return {**deepcopy(result), 'cached': False, 'age_seconds': 0.0}

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                if self.query is not None:
                    self.query.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


MiB, GiB = 1024**2, 1024**3


class WinMemory(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(p, ctypes.c_ulonglong) for p in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]


class GpuMemory(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("total", "free", "used")]


class Sampler:
    def __init__(self):
        self.nvml = ctypes.CDLL(str(Path(os.environ['SystemRoot']) / 'System32' / 'nvml.dll'))
        self.check(self.nvml.nvmlInit_v2())
        count = ctypes.c_uint()
        self.check(self.nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)))
        if count.value != 1:
            raise RuntimeError('Expected exactly one NVIDIA GPU')
        self.gpu = ctypes.c_void_p()
        self.check(self.nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self.gpu)))

    @staticmethod
    def check(code):
        if code != 0:
            raise RuntimeError(f'NVML error {code}')

    def sample(self):
        ram = WinMemory(); ram.size = ctypes.sizeof(ram)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ram)):
            raise RuntimeError('Windows RAM measurement failed')
        gpu = GpuMemory()
        self.check(self.nvml.nvmlDeviceGetMemoryInfo(self.gpu, ctypes.byref(gpu)))
        return {'ram_gib': ram.available / GiB, 'gpu_free_mib': gpu.free / MiB,
                'gpu_total_mib': gpu.total / MiB, 'gpu_used_mib': gpu.used / MiB}

    def close(self):
        self.nvml.nvmlShutdown()

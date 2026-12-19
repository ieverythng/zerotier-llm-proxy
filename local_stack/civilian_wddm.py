"""Display-only WDDM busiest-engine utilization from a retained PDH query."""

import ctypes as C
from ctypes import wintypes as W
import math
import os
import re

_COUNTER = r'\GPU Engine(*)\Utilization Percentage'
_ENGINE = re.compile(r'pid_\d+_luid_(0x[0-9a-f]+)_(0x[0-9a-f]+)_phys_(\d+)_eng_(\d+)_engtype_.+', re.I)
_MORE_DATA = 0x800007D2
_VALID = (0, 1)  # PDH_CSTATUS_VALID_DATA, PDH_CSTATUS_NEW_DATA


def busiest_engine(rows, luid=None):
    """Sum process contributions per physical engine, not across engines/adapters."""
    totals = {}
    adapters = set()
    incomplete = False
    for name, status, value in rows:
        match = _ENGINE.fullmatch(name or '')
        if not match:
            continue
        hi, lo, physical, engine = match.groups()
        adapter = (int(hi,16), int(lo,16), int(physical))
        if luid is not None and adapter[:2] != luid:
            continue
        adapters.add(adapter)
        if status not in _VALID or not math.isfinite(value) or value < 0:
            incomplete = True
            continue
        key = (adapter, int(engine))
        totals[key] = totals.get(key, 0.0) + value
    if len(adapters) != 1 or incomplete or not totals:
        return None
    return min(100.0, max(totals.values()))


class _Value(C.Structure):
    _fields_ = [('status', C.c_uint32), ('value', C.c_double)]


class _Item(C.Structure):
    _fields_ = [('name', C.c_wchar_p), ('data', _Value)]


class _GUID(C.Structure):
    _fields_ = [('bytes', C.c_ubyte*16)]


class _AdapterDesc(C.Structure):
    _fields_ = [('description', C.c_wchar*128), ('vendor', C.c_uint32),
                ('device', C.c_uint32), ('subsystem', C.c_uint32), ('revision', C.c_uint32),
                ('video', C.c_size_t), ('system', C.c_size_t), ('shared', C.c_size_t),
                ('lo', C.c_uint32), ('hi', C.c_uint32), ('flags', C.c_uint32)]


def _method(obj, slot, result, *args):
    table = C.cast(obj, C.POINTER(C.POINTER(C.c_void_p))).contents
    return C.WINFUNCTYPE(result, C.c_void_p, *args)(table[slot])


def unique_nvidia_luid():
    """Resolve one non-software NVIDIA adapter, never guess from GPU load."""
    if os.name != 'nt':
        return None
    import uuid
    factory = C.c_void_p()
    try:
        dxgi = C.WinDLL('dxgi.dll', winmode=0x800)
        create = dxgi.CreateDXGIFactory1
        create.argtypes = [C.POINTER(_GUID), C.POINTER(C.c_void_p)]
        create.restype = C.c_uint32
        iid = _GUID.from_buffer_copy(uuid.UUID('770aae78-f26f-4dba-a829-253c83d1b387').bytes_le)
        if create(C.byref(iid), C.byref(factory)):
            return None
        enumerate_adapter = _method(factory, 12, C.c_uint32, C.c_uint32, C.POINTER(C.c_void_p))
        candidates = []
        for index in range(64):
            adapter = C.c_void_p()
            status = enumerate_adapter(factory, index, C.byref(adapter))
            if status == 0x887A0002:  # DXGI_ERROR_NOT_FOUND
                return candidates[0] if len(candidates)==1 else None
            if status or not adapter:
                return None
            try:
                desc = _AdapterDesc()
                if _method(adapter, 10, C.c_uint32, C.POINTER(_AdapterDesc))(adapter, C.byref(desc)):
                    return None
                if desc.vendor == 0x10DE and not desc.flags & 2:
                    candidates.append((desc.hi, desc.lo))
            finally:
                _method(adapter, 2, C.c_uint32)(adapter)
    except (OSError, AttributeError):
        return None
    finally:
        if factory:
            _method(factory, 2, C.c_uint32)(factory)
    return None


class WddmGauge:
    def __init__(self, *, luid=None):
        self.luid = luid
        self.dll = None
        self.query = C.c_void_p()
        self.counter = C.c_void_p()
        self.primed = False
        if os.name != 'nt':
            return
        try:
            d = C.WinDLL('pdh.dll', winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
            handle = C.c_void_p
            for name, args in (
                ('PdhOpenQueryW', [W.LPCWSTR, C.c_size_t, C.POINTER(handle)]),
                ('PdhAddEnglishCounterW', [handle, W.LPCWSTR, C.c_size_t, C.POINTER(handle)]),
                ('PdhCollectQueryData', [handle]),
                ('PdhGetFormattedCounterArrayW', [handle, C.c_uint32, C.POINTER(C.c_uint32), C.POINTER(C.c_uint32), C.c_void_p]),
                ('PdhCloseQuery', [handle]),
            ):
                fn = getattr(d,name)
                fn.argtypes, fn.restype = args, C.c_uint32
            self.dll = d
            if (d.PdhOpenQueryW(None,0,C.byref(self.query)) or
                    d.PdhAddEnglishCounterW(self.query,_COUNTER,0,C.byref(self.counter))):
                self.close()
        except (OSError, AttributeError):
            self.close()

    def read(self):
        d = self.dll
        if d is None:
            return None
        if d.PdhCollectQueryData(self.query):
            self.primed = False
            return None
        if not self.primed:
            self.primed = True
            return None
        size, count = C.c_uint32(), C.c_uint32()
        flags = 0x200 | 0x8000  # PDH_FMT_DOUBLE | PDH_FMT_NOCAP100 (cap after summing)
        fmt = d.PdhGetFormattedCounterArrayW
        if fmt(self.counter,flags,C.byref(size),C.byref(count),None) != _MORE_DATA:
            return None
        for _ in range(2):  # process instances can change between the size/read calls
            if not C.sizeof(_Item) <= size.value <= 8*1024*1024:
                return None
            buf = C.create_string_buffer(size.value)
            status = fmt(self.counter,flags,C.byref(size),C.byref(count),buf)
            if status == _MORE_DATA:
                continue
            if status or not 1 <= count.value <= len(buf)//C.sizeof(_Item):
                return None
            items = (_Item*count.value).from_buffer(buf)
            return busiest_engine(((i.name,i.data.status,i.data.value) for i in items), self.luid)
        return None

    def close(self):
        if self.dll is not None and self.query:
            self.dll.PdhCloseQuery(self.query)
        self.dll = None
        self.query = C.c_void_p()
        self.counter = C.c_void_p()
        self.primed = False

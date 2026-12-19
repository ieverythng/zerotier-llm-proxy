"""Display-only host sampler. No gateway calls, model controls or process-per-frame GPU probes."""
import ctypes as C
from datetime import datetime, timezone
import os
from pathlib import Path
from queue import Empty, Full, Queue
import threading
import time

from .runtime import AggregateCpuSampler, _memory_snapshot
from .civilian_wddm import WddmGauge, unique_nvidia_luid

PERIOD = 1.0  # One newly collected display sample per second, independent of redraws.


def gpu_values(nvml, wddm):
    values = dict(nvml)
    if wddm is not None:
        values.update(gpu_utilization_percent=wddm, gpu_measure='WDDM busiest engine')
    elif 'gpu_utilization_percent' in values:
        values['gpu_measure'] = 'NVML GPU busy'
    return values


class _Usage(C.Structure):
    _fields_ = [('gpu', C.c_uint), ('memory', C.c_uint)]


class _Memory(C.Structure):
    _fields_ = [('total', C.c_ulonglong), ('free', C.c_ulonglong), ('used', C.c_ulonglong)]


class NvidiaGauges:
    def __init__(self):
        self.dll = None
        self.device = C.c_void_p()
        if os.name != 'nt':
            return
        try:
            dll = C.CDLL(str(Path(os.environ['SystemRoot'])/'System32/nvml.dll'))
            if dll.nvmlInit_v2() != 0:
                return
            self.dll = dll
            count = C.c_uint()
            if (dll.nvmlDeviceGetCount_v2(C.byref(count)) != 0 or count.value != 1 or
                    dll.nvmlDeviceGetHandleByIndex_v2(0, C.byref(self.device)) != 0):
                self.close()
        except (OSError, AttributeError, KeyError):
            self.close()

    def read(self):
        result = {}
        if self.dll is not None:
            util, memory = _Usage(), _Memory()
            if self.dll.nvmlDeviceGetUtilizationRates(self.device,C.byref(util)) == 0:
                result['gpu_utilization_percent'] = util.gpu
            if self.dll.nvmlDeviceGetMemoryInfo(self.device,C.byref(memory)) == 0:
                result.update(free_vram_mib=memory.free/2**20, total_vram_mib=memory.total/2**20)
        return result

    def close(self):
        if self.dll is not None:
            self.dll.nvmlShutdown()
            self.dll = None


class HostFeed:
    """One sampling thread while visible. Drain from the UI; late frames never trigger catch-up bursts."""
    def __init__(self):
        self.samples = Queue(maxsize=12)
        self.stop = threading.Event()
        self.visible_at = time.monotonic()
        self.thread = threading.Thread(target=self._run, daemon=True, name='relay-host-gauges')

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(timeout=1)

    def drain(self):
        self.visible_at = time.monotonic()
        while True:
            try:
                yield self.samples.get_nowait()
            except Empty:
                return

    def _run(self):
        gpu, cpu = NvidiaGauges(), AggregateCpuSampler()
        luid = unique_nvidia_luid()
        wddm = WddmGauge(luid=luid) if luid is not None else None
        deadline = time.monotonic()
        try:
            while not self.stop.is_set():
                started = time.monotonic()
                if started-self.visible_at < 1:
                    stamp = datetime.now(timezone.utc)
                    values = cpu.sample()
                    try:
                        free,total = _memory_snapshot()
                        values.update(available_ram_gib=free,total_ram_gib=total)
                    except (RuntimeError, ValueError, OSError):
                        pass
                    try:
                        nvml = gpu.read()
                    except (OSError, AttributeError):
                        nvml = {}
                    try:
                        engine = wddm.read() if wddm is not None else None
                    except (OSError, AttributeError, ValueError):
                        engine = None
                    values.update(gpu_values(nvml, engine))
                    try:
                        self.samples.put_nowait((stamp,values))
                    except Full:
                        # Keep the latest collection for a returning renderer.
                        try:
                            self.samples.get_nowait()
                        except Empty:
                            pass
                        self.samples.put_nowait((stamp,values))
                elif wddm is not None:
                    wddm.primed = False  # Do not present an idle-window delta on return.
                deadline += PERIOD
                end = time.monotonic()
                if deadline <= end:
                    deadline = end + PERIOD
                self.stop.wait(deadline-end)
        finally:
            try:
                if wddm is not None:
                    wddm.close()
            finally:
                gpu.close()

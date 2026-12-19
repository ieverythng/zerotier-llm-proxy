"""Per-user, local-machine discovery for the private resident control plane (Windows)."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import tempfile


class _Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data, *, seal):
    if os.name != 'nt':
        raise OSError('Resident discovery requires Windows current-user DPAPI.')
    if not 0 < len(data) <= 8192:
        raise ValueError('Invalid discovery record size.')
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, result = _Blob(len(data), buf), _Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    call = crypt.CryptProtectData if seal else crypt.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    call.restype = wintypes.BOOL
    # UI forbidden, never CRYPTPROTECT_LOCAL_MACHINE. Neither key nor plaintext goes to argv.
    if not call(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ValueError('Cannot authenticate account-local discovery record.')
    free = ctypes.WinDLL('kernel32').LocalFree
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
    try:
        if not 0 < result.size <= 8192:
            raise ValueError('Invalid discovery result size.')
        return ctypes.string_at(result.data, result.size)
    finally:
        free(result.data)


@dataclass(frozen=True)
class Contact:
    owner: str
    port: int
    key: str = field(repr=False)

    def __post_init__(self):
        if not (isinstance(self.owner, str) and re.fullmatch('[a-f0-9]{32}', self.owner)
                and type(self.port) is int and 1 <= self.port <= 65535
                and isinstance(self.key, str) and re.fullmatch('[a-f0-9]{64}', self.key)):
            raise ValueError('Malformed resident contact.')

    @classmethod
    def new(cls, port):
        return cls(secrets.token_hex(16), port, secrets.token_hex(32))


def publish(directory: Path, contact: Contact):
    """Owner calls under the canonical exclusive reservation. Old records grant no liveness."""
    sealed = _dpapi(json.dumps(['watson.resident-control/v1', contact.owner, contact.port, contact.key]).encode(), seal=True)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
        path = Path(out.name)
        try:
            out.write(sealed)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close(); path.unlink(missing_ok=True); raise
    try:
        os.replace(path, directory/'resident.dpapi')
    finally:
        path.unlink(missing_ok=True)


def discover(directory: Path):
    with (directory/'resident.dpapi').open('rb') as f:
        row = json.loads(_dpapi(f.read(8193), seal=False))
    if not isinstance(row, list) or len(row) != 4 or row[0] != 'watson.resident-control/v1':
        raise ValueError('Unsupported resident contact.')
    return Contact(*row[1:])

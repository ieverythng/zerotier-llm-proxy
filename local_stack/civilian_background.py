"""Detached, bounded owner for one fixed stock Compact text check (Windows)."""
from dataclasses import dataclass
from http.client import HTTPException
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

from .civilian_admission import compact_session
from .civilian_discovery import discover
from .civilian_profiles import digest, preview, read_catalog
from .civilian_resident_control import request

CANONICAL = Path(__file__).resolve().parents[1]
START_SECONDS = 135
LEASE_SECONDS = 900
CHECK_RESERVE_SECONDS = 55
REFUSALS = {
    'selection': 'Catalog selection changed or is not the supported stock Compact text preset.',
    'admission': 'Native owner admission or READY verification failed; check the shared stopped state and memory floors.',
    'publication': 'Native owner could not publish or maintain authenticated readiness.',
    'deadline': 'Startup deadline expired; no ready owner was accepted.',
}


def resident_directory():
    return CANONICAL / '.runtime/civilian-watson/resident'


@dataclass(frozen=True)
class Launch:
    nonce: str
    digest: str
    deadline: float


def error_path(nonce):
    if not isinstance(nonce, str) or not re.fullmatch('[a-f0-9]{32}', nonce):
        raise ValueError('Invalid launch nonce.')
    return resident_directory() / f'{nonce}.refused'


def select(catalog, profile, preset, repository, expected):
    selection = preview(read_catalog(catalog), profile, preset, repository=repository)
    if digest('background-check', selection) != expected:
        raise ValueError(REFUSALS['selection'])
    context, cap, vision = compact_session(selection)
    if vision or cap < 32:
        raise ValueError('The detached check requires a stock Compact text preset with at least 32 output tokens.')
    return context, cap


def start_background(selection, catalog_path, *, repository=None, expected_digest):
    """Explicitly confirmed action; spawn once and return without waiting for READY."""
    if os.name != 'nt':
        raise OSError('Detached stock owner requires Windows.')
    if digest('background-check', selection) != expected_digest:
        raise ValueError(REFUSALS['selection'])
    catalog = Path(catalog_path).resolve(strict=True)
    profile = selection['profile_id']
    preset = selection['preset_id'] if selection['selection'] == 'explicit' else None
    select(catalog, profile, preset, repository, expected_digest)
    now = time.monotonic()
    launch = Launch(secrets.token_hex(16), expected_digest, now + START_SECONDS)
    script = Path(__file__).resolve().parents[1] / 'artifacts/qwen4-civilian/background_owner.py'
    args = [sys._base_executable, '-I', '-B', str(script), '--catalog', str(catalog), '--profile', profile,
            '--nonce', launch.nonce, '--digest', launch.digest, '--started', repr(now)]
    if preset is not None:
        args.extend(('--preset', preset))
    if repository is not None:
        args.extend(('--repository', repository))
    try:
        subprocess.Popen(args, cwd=script.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True,
                         creationflags=0x8 | 0x200)  # Detach the console, not the enclosing Windows Job.
    except OSError:
        raise OSError('Cannot detach the stock owner from the Deck process/job; no retry.') from None
    return launch


def observe_launch(launch):
    """One observation, never trust an old DPAPI record or an unauthenticated READY flag."""
    path = error_path(launch.nonce)
    try:
        with path.open('rb') as stream:
            code = stream.read(32).decode('ascii')
        if code in REFUSALS:
            return {'state': 'refused', 'message': REFUSALS[code]}
    except (OSError, UnicodeError):
        pass
    try:
        contact = discover(resident_directory())
        if contact.owner == launch.nonce:
            phase, identity = request(contact, 'launch-proof')
            if identity == launch.digest and phase in ('idle', 'busy'):
                return {'state': 'ready', 'activity': phase}
    except (OSError, ValueError, TypeError, EOFError, HTTPException):
        pass
    if time.monotonic() >= launch.deadline:
        return {'state': 'expired', 'message': REFUSALS['deadline']}
    return {'state': 'starting'}

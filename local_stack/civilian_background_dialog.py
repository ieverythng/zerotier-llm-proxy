"""Explicit stock Compact resident controls and an operator-only smoke helper."""
from http.client import HTTPException
import time

from .civilian_background import observe_launch, resident_directory, start_background
from .civilian_discovery import discover
from .civilian_resident_control import request

_FAILURES = (OSError, ValueError, TypeError, EOFError, HTTPException)
_UNVERIFIED = 'No authenticated resident reply. State unknown; a stale contact does not prove absence.'
_STOP_INTENT = 'Idle-stop acknowledged. Unload not verified.'


def _status(contact):
    phase, ticket = request(contact, 'status')
    if (phase not in ('idle', 'busy', 'stopping')
            or (not isinstance(ticket, list) if phase == 'idle' else ticket is not None)):
        raise ValueError('Invalid resident status.')
    return phase, ticket


def _fixed_check(contact):
    phase, ticket = request(contact, 'prepare-check')
    if phase != 'idle' or not isinstance(ticket, list):
        raise ValueError('No fresh check ticket.')
    phase, facts = request(contact, 'dsh-check', ticket)
    if phase != 'verified' or not isinstance(facts, dict):
        raise ValueError('Invalid check evidence.')
    names = ('fresh_input', 'actual_output', 'total_tokens')
    counts = tuple(facts.get(name) for name in names)
    if not all(type(count) is int and 0 <= count <= 2**24 for count in counts):
        raise ValueError('Invalid check counts.')
    return dict(zip(names, counts))


def _idle_stop(contact, ticket):
    if request(contact, 'stop', ticket) != ('stopping', None):
        raise ValueError('No acknowledged stop intent.')


def resident_dialog(*, read=input, show=print):
    """One observation per Deck key press. Call with terminal in cooked mode."""
    try:
        contact = discover(resident_directory())
        phase, ticket = _status(contact)
    except _FAILURES:
        return _UNVERIFIED
    label = f'Resident owner …{contact.owner[-8:]}: {phase}.'
    show(label)
    if phase != 'idle':
        return label + ' No check or stop requested.'
    try:
        decision = read('Type CHECK for one fixed DSH check, STOP for idle-stop, or Enter to return: ')
    except (EOFError, KeyboardInterrupt):
        return 'Resident dialog cancelled. No action requested.'
    if decision == 'CHECK':
        try:
            counts = _fixed_check(contact)
            return f"Fixed DSH check verified: {counts['fresh_input']} fresh input, {counts['actual_output']} generated tokens."
        except _FAILURES:
            return 'Fixed DSH check not verified; no retry or fallback.'
    if decision == 'STOP':
        try:
            _idle_stop(contact, ticket)  # Deliberately use the ticket reviewed before typing STOP.
            return _STOP_INTENT
        except _FAILURES:
            return 'Idle-stop not verified. Ticket may have changed or expired; no retry. Unload unknown.'
    return 'No resident action requested.'


def run_confirmed_smoke(selection, catalog_path, *, expected_digest, confirmation, repository=None):
    """Operator-only: confirm LAUNCH CHECK STOP to run one launch/check/idle-stop.

    Call with a preview and its `digest('background-check', selection)` after
    reviewing the exact choice. This starts the fixed backend if native gates
    pass. A stop acknowledgement or contact loss alone cannot prove unload;
    independently verify owner and GPU teardown before recording an unload pass.
    No retries, fallback, unrelated resident adoption, or forced cleanup.
    """
    if confirmation != 'LAUNCH CHECK STOP':
        return {'launch': 'not_requested', 'check': 'not_requested', 'stop': 'not_requested', 'unload_verified': False}
    result = {'launch': 'not_verified', 'check': 'not_requested', 'stop': 'not_requested', 'unload_verified': False}
    try:
        launch = start_background(selection, catalog_path, repository=repository, expected_digest=expected_digest)
    except _FAILURES:
        return result
    return verify_launched_smoke(launch)


def verify_launched_smoke(launch):
    """Check only this confirmed generation, including after its launcher has exited."""
    result = {'launch':'not_verified','check':'not_requested','stop':'not_requested','unload_verified':False}
    while time.monotonic() < launch.deadline:
        outcome = observe_launch(launch)['state']
        if outcome != 'starting':
            break
        time.sleep(min(0.25, max(0, launch.deadline - time.monotonic())))
    else:
        outcome = 'expired'
    result['launch'] = outcome
    if outcome != 'ready':
        return result
    try:
        contact = discover(resident_directory())
        if contact.owner != launch.nonce or request(contact, 'launch-proof') != ('idle', launch.digest):
            raise ValueError('Launch identity or idle state changed.')
    except _FAILURES:
        result['launch'] = 'identity_or_idle_not_verified'
        return result
    try:
        result['check'] = 'not_verified'
        result['counts'] = _fixed_check(contact)
        result['check'] = 'verified'
    except _FAILURES:
        pass
    finally:
        result['stop'] = 'not_verified'
        try:
            phase, ticket = _status(contact)
            if phase == 'idle':
                _idle_stop(contact, ticket)
                result['stop'] = 'acknowledged'
            else:
                result['stop'] = f'not_requested_{phase}'
        except _FAILURES:
            pass
    return result

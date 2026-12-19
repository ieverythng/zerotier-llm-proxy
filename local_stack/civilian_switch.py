"""One confirmed round trip: guarded shared release, private native console, verified return."""
import time

from .civilian_admission import compact_session, require_memory
from .civilian_profiles import digest
from .registry import StackError


def switch_session(selection, *, lifecycle, resolve, check_files, sample, run_native, confirm, tell=print, clock=time.monotonic):
    """The lifecycle owns process identity, acknowledgements and recovery. No fallback or automatic retry."""
    context, cap, vision = compact_session(selection)
    target = digest('switch-preview',selection)
    def check_target():
        if digest('switch-preview',resolve()) != target:
            raise StackError('Selected profile changed; reopen the switch preview.',409)
        check_files()
    check_target()
    # Native startup headroom cannot be inferred while a different model owns VRAM.
    # Validate ordinary margins here, then apply startup limits *after* verified release.
    started = clock()
    try:
        source = lifecycle.handoff_source()
    except StackError as exc:
        if exc.status in (404,501):
            raise StackError('Installed gateway or supervisor does not support guarded switch and return; no stop requested.',501) from exc
        raise
    require_memory(sample())
    review = (f"Pause {source['model']} ({source['context']:,} positions, {source['route']}, instance …{source['instance'][-8:]})\n"
              f"Open {selection['profile_id']}/{selection['preset_id']}: stock Strata Compact, {context:,} positions, "
              f"{cap:,} output ceiling, vision {'CPU' if vision else 'off'}.\n"
              f"Shared clients will be offline. On exit or native failure, attempt to restore {source['model']} at "
              f"{source['context']:,} on the original route. Return requires an empty host and an unexpired 12-hour ticket.")
    if confirm(review) is not True:
        return 'cancelled'
    check_target()
    require_memory(sample())
    if not 0 <= clock()-started <= 20:
        raise StackError('Switch review expired; no release requested.',409)
    release = lifecycle.stop_handoff_source(source)
    ticket = release.get('return_ticket') if isinstance(release,dict) else None
    if (not isinstance(ticket,dict) or release.get('status')!='stopped' or release.get('state')!='stopped' or
            release.get('running') is not False or any(ticket.get(k)!=source[k] for k in
                                                      ('generation','instance','model','context','configuration_stamp','route'))):
        raise StackError('Shared release is uncertain. No native launch or automatic retry; inspect stack status.',503)
    try:
        check_target()
        require_memory(sample(),startup=True)
        run_native()  # Returns only after the native job and its exclusive host reservation close.
    finally:
        # Do not let a failed console write, native exception, EOF or Ctrl+C skip an acknowledged return.
        try:
            back = lifecycle.restore_handoff(ticket)
        except Exception as exc:
            raise StackError('Shared return not verified. Do not retry blindly; inspect the stack and its private logs.',503) from exc
        if (not isinstance(back,dict) or back.get('status')!='restored' or not back.get('instance') or
                back['instance']==source['instance'] or not back.get('generation') or back['generation']==source['generation'] or
                any(back.get(k)!=source[k] for k in ('model','context','configuration_stamp','route'))):
            raise StackError('No verified matching shared resident after return. Inspect stack status.',503)
        tell(f"Verified return: {back['model']} at {back['context']:,} positions on {back['route']}.")
    return 'restored'

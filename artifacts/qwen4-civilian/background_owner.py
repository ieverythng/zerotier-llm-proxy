"""Private detached child entry point; no alternate engine, launch host or prompt."""
import argparse
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE)]

from local_stack.civilian_background import (
    CANONICAL, CHECK_RESERVE_SECONDS, LEASE_SECONDS, START_SECONDS, error_path,
    resident_directory, select,
)
from local_stack.civilian_discovery import publish
from local_stack.civilian_provider import check_resident, resident_guard
from local_stack.civilian_resident_control import control_endpoint


class PublicationError(RuntimeError):
    pass


def require_time(deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError('Owner deadline expired.')


def serve(args, directory, *, engine_factory, sample, startup, expires):
    context, cap = select(args.catalog, args.profile, args.preset, args.repository, args.digest)
    require_time(startup)
    with tempfile.TemporaryDirectory(prefix='owner-', dir=directory) as work:
        with engine_factory(Path(work), context, startup) as engine:
            require_time(startup)
            verify = resident_guard(engine, sample)

            def run_fixed():
                require_time(expires - CHECK_RESERVE_SECONDS)
                return check_resident(engine, cap, sample)

            with control_endpoint(verify=verify, check=run_fixed,
                                  launch_nonce=args.nonce, launch_digest=args.digest) as state:
                verify()
                require_time(startup)
                try:
                    publish(directory, state.contact)
                except (OSError, ValueError):
                    raise PublicationError('Cannot publish owner contact.') from None
                while not state.stop_requested.wait(min(0.5, max(0, expires - time.monotonic()))):
                    if (time.monotonic() >= expires or engine.process.poll() is not None
                            or engine.guard.reason):
                        break


def native_engine(work, context, startup):
    # Use the fixed existing native launcher, not a path or arguments from the catalog.
    from bench import Engine, HOST, Prompt
    if HOST != CANONICAL:
        raise RuntimeError('Canonical guard target mismatch.')

    class DeadlineEngine(Engine):
        def __enter__(self):
            require_time(startup)  # Before canonical exclusive reserve_native admission.
            return super().__enter__()

        def _start(self, job):
            require_time(startup)  # Recheck after canonical stopped/memory checks.
            return super()._start(job)

        def _recv(self, end):
            return super()._recv(min(end, startup) if not hasattr(self, 'instance_id') else end)

    return DeadlineEngine(work, Prompt(), context, 512, False)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--catalog', type=Path, required=True)
    cli.add_argument('--profile', required=True)
    cli.add_argument('--preset')
    cli.add_argument('--repository')
    cli.add_argument('--nonce', required=True)
    cli.add_argument('--digest', required=True)
    cli.add_argument('--started', type=float, required=True)
    args = cli.parse_args()
    if os.name != 'nt' or not math.isfinite(args.started) or not 0 <= time.monotonic() - args.started < START_SECONDS:
        return 2
    startup, expires = args.started + START_SECONDS, args.started + LEASE_SECONDS
    directory = resident_directory()
    code = 'selection'
    try:
        refusal = error_path(args.nonce)
        select(args.catalog, args.profile, args.preset, args.repository, args.digest)
        require_time(startup)
        directory.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, TypeError, KeyError):
        # Never publish untrusted exception contents or CLI parameters.
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with error_path(args.nonce).open('x', encoding='ascii') as out:
                out.write(code)
        except (OSError, ValueError):
            pass
        return 2
    # The owned Windows Job has KILL_ON_JOB_CLOSE. Hard expiry terminates only
    # this owner, causing Windows to reap its admitted job even if cleanup stalls.
    timer = threading.Timer(max(0, expires - time.monotonic()), os._exit, args=(3,))
    timer.daemon = True
    timer.start()
    try:
        from bench import sample
        serve(args, directory, engine_factory=native_engine, sample=sample, startup=startup, expires=expires)
        return 0
    except Exception as exc:
        code = ('publication' if isinstance(exc, PublicationError) else
                'deadline' if isinstance(exc, TimeoutError) or time.monotonic() >= startup else 'admission')
        try:
            with refusal.open('x', encoding='ascii') as out:
                out.write(code)
        except OSError:
            pass
        return 2
    finally:
        timer.cancel()


if __name__ == '__main__':
    raise SystemExit(main())

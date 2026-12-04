"""Offline admission model for one worker, assumed idle at construction.

Calls are serialized under one lock. A returned dispatch lease is the point of
no return: its holder may attempt dispatch once; this model never calls the
worker or retries the attempt. Every terminal dispatch drains until a fresh,
matching idle challenge is acknowledged by the pinned worker authority.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
from threading import Lock
import time
from typing import Callable


class Outcome(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    BUSY = "busy"
    UNAVAILABLE = "unavailable"


class WorkerAuthority:
    """An in-process capability, not a credential or a transport authenticator."""

    __slots__ = ()


class IdleChallenge:
    """Opaque identity issued only after a dispatch enters draining."""

    __slots__ = ()


@dataclass(eq=False, slots=True)
class Ticket:
    """Caller-held outcome storage; the queue retains no terminal history."""

    _owner: object = field(repr=False)
    _outcome: Outcome | None = field(default=None, init=False, repr=False)


@dataclass(eq=False, frozen=True, slots=True)
class Dispatch:
    """One attempt for this ticket. Ownership is checked by object identity."""

    ticket: Ticket


@dataclass(frozen=True, slots=True)
class Admission:
    ticket: Ticket
    lease: Dispatch | None = None


def _seconds(value: float) -> float:
    if type(value) not in (int, float):
        raise ValueError("Seconds must be finite numbers")
    try:
        value = float(value)
    except OverflowError as exc:
        raise ValueError("Seconds must be finite numbers") from exc
    if not math.isfinite(value):
        raise ValueError("Seconds must be finite numbers")
    return value


class AdmissionQueue:
    """Bounded FIFO with no background threads, payloads, or replay state.

    ``max_pending`` excludes the sole active/draining lease. Waiting is opt-in
    and expires at equality with the absolute monotonic deadline. Operations
    that inspect/change pending work advance fake or real time on demand; the
    injected clock must be nonblocking and non-reentrant. A broken clock closes
    admission for this queue's lifetime without releasing its worker lease.
    """

    def __init__(
        self,
        max_pending: int,
        *,
        max_wait_seconds: float,
        authority: WorkerAuthority,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(max_pending) is not int or max_pending < 0:
            raise ValueError("max_pending must be a nonnegative integer")
        self._max_wait = _seconds(max_wait_seconds)
        if self._max_wait <= 0:
            raise ValueError("max_wait_seconds must be positive")
        if type(authority) is not WorkerAuthority:
            raise ValueError("A worker authority is required")
        self._max_pending = max_pending
        self._authority = authority
        self._clock = clock
        self._lock = Lock()
        self._owner = object()
        self._last_now: float | None = None
        self._closed = False
        self._pending: dict[Ticket, float] = {}
        self._lease: Dispatch | None = None
        self._challenge: IdleChallenge | None = None

    def _advance_time(self) -> float | None:
        if self._closed:
            return None
        try:
            now = _seconds(self._clock())
            if self._last_now is not None and now < self._last_now:
                raise ValueError("Monotonic clock went backwards")
        except Exception:
            self._closed = True
            for ticket in self._pending:
                ticket._outcome = Outcome.UNAVAILABLE
            self._pending.clear()
            return None
        self._last_now = now
        for ticket in [ticket for ticket, deadline in self._pending.items() if now >= deadline]:
            del self._pending[ticket]
            ticket._outcome = Outcome.EXPIRED
        return now

    def _dispatch(self, ticket: Ticket) -> Dispatch:
        self._lease = Dispatch(ticket)
        return self._lease

    def submit(self, *, wait_seconds: float = 0) -> Admission:
        """Return an immediate lease, a waiting ticket, or a terminal ticket."""
        wait = _seconds(wait_seconds)
        if not 0 <= wait <= self._max_wait:
            raise ValueError("wait_seconds is outside the configured bounds")
        with self._lock:
            ticket = Ticket(self._owner)
            now = self._advance_time()
            if now is None:
                ticket._outcome = Outcome.UNAVAILABLE
            elif self._lease is None and not self._pending:
                return Admission(ticket, self._dispatch(ticket))
            elif wait == 0 or len(self._pending) >= self._max_pending:
                ticket._outcome = Outcome.BUSY
            else:
                deadline = now + wait
                if not math.isfinite(deadline) or deadline <= now:
                    ticket._outcome = Outcome.EXPIRED
                else:
                    self._pending[ticket] = deadline
            return Admission(ticket)

    def dispatch_next(self) -> Dispatch | None:
        """Claim the oldest unexpired ticket if the single slot is idle."""
        with self._lock:
            if self._advance_time() is None or self._lease is not None or not self._pending:
                return None
            ticket = next(iter(self._pending))
            del self._pending[ticket]
            return self._dispatch(ticket)

    def outcome(self, ticket: Ticket) -> Outcome | None:
        """Read the immutable terminal outcome, or None while waiting/active."""
        with self._lock:
            if type(ticket) is not Ticket or ticket._owner is not self._owner:
                raise ValueError("Ticket belongs to a different queue")
            self._advance_time()
            return ticket._outcome

    def cancel(self, ticket: Ticket) -> bool:
        """Cancel waiting work outright; after dispatch, cancel and drain."""
        with self._lock:
            self._advance_time()
            if type(ticket) is not Ticket or ticket._owner is not self._owner:
                return False
            if ticket in self._pending:
                del self._pending[ticket]
                ticket._outcome = Outcome.CANCELLED
                return True
            if self._lease is not None and self._lease.ticket is ticket and self._challenge is None:
                self._drain(Outcome.CANCELLED)
                return True
            return False

    def _drain(self, outcome: Outcome) -> None:
        assert self._lease is not None
        self._lease.ticket._outcome = outcome
        self._challenge = IdleChallenge()

    def finish(self, lease: Dispatch, outcome: Outcome) -> bool:
        """Record completion or failure, including uncertain or partial sends."""
        if outcome is not Outcome.COMPLETED and outcome is not Outcome.FAILED:
            raise ValueError("Only completion or failure can finish a dispatch")
        with self._lock:
            if self._lease is None or self._lease is not lease or self._challenge is not None:
                return False
            self._drain(outcome)
            return True

    def idle_challenge(self, lease: Dispatch) -> IdleChallenge | None:
        """Get the challenge for this draining lease, not for current work."""
        with self._lock:
            return self._challenge if self._lease is lease else None

    def acknowledge_idle(self, challenge: IdleChallenge, *, authority: WorkerAuthority) -> bool:
        """Release only on matching proof from the pinned worker adapter.

        The adapter must acknowledge only after checking that the attempt is
        quiescent and cannot still start (e.g. a delayed dispatch). Unverified
        idle observations must not be forwarded; no timeout substitutes for
        proof. The capability is an offline stand-in for that authentication.
        """
        with self._lock:
            if authority is not self._authority or self._challenge is None or challenge is not self._challenge:
                return False
            self._lease = None
            self._challenge = None
            return True

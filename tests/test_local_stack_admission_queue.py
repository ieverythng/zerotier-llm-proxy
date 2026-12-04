"""Synthetic single-worker lifecycle tests; no gateway, transport, or real timers."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest

from local_stack.admission_queue import AdmissionQueue, IdleChallenge, Outcome, WorkerAuthority


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class AdmissionQueueTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.authority = WorkerAuthority()
        self.queue = AdmissionQueue(2, max_wait_seconds=10, authority=self.authority, clock=self.clock)

    def test_expired_waiter_never_dispatches_and_new_arrival_does_not_barge(self):
        queue = self.queue
        a = queue.submit()
        self.assertIsNotNone(a.lease)
        b = queue.submit(wait_seconds=2)
        c = queue.submit(wait_seconds=8)
        self.assertIsNone(b.lease)
        self.assertIsNone(c.lease)
        self.assertTrue(queue.cancel(a.ticket))
        self.assertEqual(queue.outcome(a.ticket), Outcome.CANCELLED)
        self.assertFalse(queue.finish(a.lease, Outcome.COMPLETED))
        self.assertIsNone(queue.dispatch_next())

        self.clock.now = 102.0  # Expiry is inclusive, even with no timer tick.
        challenge = queue.idle_challenge(a.lease)
        self.assertTrue(queue.acknowledge_idle(challenge, authority=self.authority))
        d = queue.submit(wait_seconds=8)
        self.assertIsNone(d.lease)
        self.assertEqual(queue.outcome(b.ticket), Outcome.EXPIRED)
        lease = queue.dispatch_next()
        self.assertIs(lease.ticket, c.ticket)
        self.assertIsNone(queue.dispatch_next())
        self.assertIsNone(queue.outcome(d.ticket))

    def race(self, first, second):
        start = Barrier(3, timeout=5)

        def run(action):
            start.wait()
            return action()

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(run, first)
            right = pool.submit(run, second)
            start.wait()
            return left.result(timeout=5), right.result(timeout=5)

    def test_idle_proof_must_be_fresh_bound_and_authenticated(self):
        queue = self.queue
        a = queue.submit()
        b = queue.submit(wait_seconds=5)
        c = queue.submit(wait_seconds=5)
        self.assertIsNone(queue.idle_challenge(a.lease))
        self.assertFalse(queue.acknowledge_idle(IdleChallenge(), authority=self.authority))
        self.assertTrue(queue.finish(a.lease, Outcome.FAILED))  # Includes uncertain/partial dispatch.
        first = queue.idle_challenge(a.lease)
        self.assertIsNotNone(first)
        self.assertFalse(queue.acknowledge_idle(first, authority=WorkerAuthority()))
        self.assertFalse(queue.acknowledge_idle(IdleChallenge(), authority=self.authority))
        self.assertIsNone(queue.dispatch_next())
        self.assertTrue(queue.acknowledge_idle(first, authority=self.authority))
        self.assertFalse(queue.acknowledge_idle(first, authority=self.authority))

        b_lease = queue.dispatch_next()
        self.assertIs(b_lease.ticket, b.ticket)  # A was not retried.
        self.assertFalse(queue.finish(a.lease, Outcome.COMPLETED))
        self.assertTrue(queue.finish(b_lease, Outcome.COMPLETED))
        self.assertIsNone(queue.idle_challenge(a.lease))
        second = queue.idle_challenge(b_lease)
        self.assertFalse(queue.acknowledge_idle(first, authority=self.authority))
        self.assertIsNone(queue.dispatch_next())
        self.assertTrue(queue.acknowledge_idle(second, authority=self.authority))
        self.assertIs(queue.dispatch_next().ticket, c.ticket)
        self.assertEqual(queue.outcome(a.ticket), Outcome.FAILED)
        self.assertEqual(queue.outcome(b.ticket), Outcome.COMPLETED)

    def test_opt_in_and_pending_bound_survive_cancellation_and_expiry(self):
        queue = self.queue
        active = queue.submit()
        early = queue.submit(wait_seconds=1)
        disconnect = queue.submit(wait_seconds=6)
        self.assertEqual(queue.outcome(queue.submit().ticket), Outcome.BUSY)
        self.assertEqual(queue.outcome(queue.submit(wait_seconds=6).ticket), Outcome.BUSY)
        self.assertTrue(queue.cancel(disconnect.ticket))
        self.assertFalse(queue.cancel(disconnect.ticket))
        next_waiter = queue.submit(wait_seconds=6)
        self.clock.now += 1
        last_waiter = queue.submit(wait_seconds=6)
        self.assertEqual(queue.outcome(early.ticket), Outcome.EXPIRED)
        self.assertEqual(queue.outcome(disconnect.ticket), Outcome.CANCELLED)
        self.assertEqual(queue.outcome(queue.submit(wait_seconds=6).ticket), Outcome.BUSY)
        self.assertIsNone(queue.outcome(last_waiter.ticket))
        self.assertTrue(queue.finish(active.lease, Outcome.COMPLETED))
        self.assertTrue(queue.acknowledge_idle(queue.idle_challenge(active.lease), authority=self.authority))
        self.assertIs(queue.dispatch_next().ticket, next_waiter.ticket)

    def test_dispatch_and_cancel_at_exact_deadline_both_refuse_expired_ticket(self):
        queue = self.queue
        a = queue.submit()
        b = queue.submit(wait_seconds=2)
        c = queue.submit(wait_seconds=3)
        self.assertTrue(queue.finish(a.lease, Outcome.COMPLETED))
        self.assertTrue(queue.acknowledge_idle(queue.idle_challenge(a.lease), authority=self.authority))
        self.clock.now += 2
        lease, cancelled = self.race(queue.dispatch_next, lambda: queue.cancel(b.ticket))
        self.assertIs(lease.ticket, c.ticket)
        self.assertFalse(cancelled)
        self.assertEqual(queue.outcome(b.ticket), Outcome.EXPIRED)

    def test_dispatch_race_has_one_winner_and_keeps_draining_slot(self):
        queue = self.queue
        a = queue.submit()
        b = queue.submit(wait_seconds=5)
        c = queue.submit(wait_seconds=5)
        self.assertTrue(queue.cancel(a.ticket))
        challenge = queue.idle_challenge(a.lease)
        receipts = self.race(
            lambda: queue.acknowledge_idle(challenge, authority=self.authority),
            lambda: queue.acknowledge_idle(challenge, authority=self.authority),
        )
        self.assertCountEqual(receipts, [True, False])
        leases = self.race(queue.dispatch_next, queue.dispatch_next)
        self.assertEqual(sum(lease is None for lease in leases), 1)
        winner = next(lease for lease in leases if lease is not None)
        self.assertIs(winner.ticket, b.ticket)
        completed, cancelled = self.race(
            lambda: queue.finish(winner, Outcome.COMPLETED),
            lambda: queue.cancel(b.ticket),
        )
        self.assertCountEqual([completed, cancelled], [True, False])
        self.assertEqual(queue.outcome(b.ticket), Outcome.COMPLETED if completed else Outcome.CANCELLED)
        self.assertIsNone(queue.dispatch_next())
        self.assertTrue(queue.acknowledge_idle(queue.idle_challenge(winner), authority=self.authority))
        self.assertIs(queue.dispatch_next().ticket, c.ticket)

    def test_invalid_or_regressed_clock_closes_admission_without_releasing_lease(self):
        for invalid_now in (99.0, float("nan"), float("inf")):
            with self.subTest(invalid_now=invalid_now):
                clock = FakeClock()
                queue = AdmissionQueue(1, max_wait_seconds=5, authority=self.authority, clock=clock)
                active = queue.submit()
                waiting = queue.submit(wait_seconds=2)
                clock.now = invalid_now
                self.assertIsNone(queue.dispatch_next())
                self.assertEqual(queue.outcome(waiting.ticket), Outcome.UNAVAILABLE)
                self.assertIsNone(queue.outcome(active.ticket))
                self.assertTrue(queue.cancel(active.ticket))
                challenge = queue.idle_challenge(active.lease)
                self.assertTrue(queue.acknowledge_idle(challenge, authority=self.authority))
                clock.now = 103.0
                new = queue.submit()
                self.assertIsNone(new.lease)
                self.assertEqual(queue.outcome(new.ticket), Outcome.UNAVAILABLE)

    def test_drain_cannot_be_timed_out_and_stale_tickets_cannot_cancel_next(self):
        queue = self.queue
        a = queue.submit()
        b = queue.submit(wait_seconds=5)
        self.assertTrue(queue.cancel(a.ticket))
        self.clock.now += 1_000
        self.assertIsNone(queue.dispatch_next())
        self.assertEqual(queue.outcome(b.ticket), Outcome.EXPIRED)
        self.assertEqual(queue.outcome(queue.submit().ticket), Outcome.BUSY)
        self.assertTrue(queue.acknowledge_idle(queue.idle_challenge(a.lease), authority=self.authority))
        c = queue.submit()
        self.assertIsNotNone(c.lease)
        self.assertFalse(queue.cancel(a.ticket))
        self.assertIsNone(queue.outcome(c.ticket))

    def test_later_deadline_expiry_frees_capacity_without_reordering_the_head(self):
        queue = self.queue
        a = queue.submit()
        head = queue.submit(wait_seconds=8)
        short_wait = queue.submit(wait_seconds=1)
        self.clock.now += 1
        tail = queue.submit(wait_seconds=8)
        self.assertEqual(queue.outcome(short_wait.ticket), Outcome.EXPIRED)
        self.assertIsNone(queue.outcome(tail.ticket))
        self.assertTrue(queue.cancel(a.ticket))
        self.assertTrue(queue.acknowledge_idle(queue.idle_challenge(a.lease), authority=self.authority))
        self.assertIs(queue.dispatch_next().ticket, head.ticket)

    def test_cancel_racing_dispatch_either_removes_the_waiter_or_drains_its_lease(self):
        queue = self.queue
        a = queue.submit()
        b = queue.submit(wait_seconds=4)
        c = queue.submit(wait_seconds=6)
        self.assertTrue(queue.finish(a.lease, Outcome.COMPLETED))
        self.assertTrue(queue.acknowledge_idle(queue.idle_challenge(a.lease), authority=self.authority))
        self.clock.now += 1
        lease, cancelled = self.race(queue.dispatch_next, lambda: queue.cancel(b.ticket))
        self.assertTrue(cancelled)
        self.assertEqual(queue.outcome(b.ticket), Outcome.CANCELLED)
        self.assertIsNone(queue.dispatch_next())
        if lease.ticket is b.ticket:
            self.assertTrue(queue.acknowledge_idle(queue.idle_challenge(lease), authority=self.authority))
            lease = queue.dispatch_next()
        self.assertIs(lease.ticket, c.ticket)

    def test_wait_must_be_finite_and_configured(self):
        for wait in (-1, 11, float("inf"), float("nan"), True):
            with self.subTest(wait=wait), self.assertRaises(ValueError):
                self.queue.submit(wait_seconds=wait)
        self.assertIsNotNone(self.queue.submit(wait_seconds=10).lease)

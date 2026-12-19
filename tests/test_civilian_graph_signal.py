from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import exp
import unittest

from local_stack.civilian_graph_signal import project_series
from local_stack.resource_history import ResourceHistory, ResourceSample

_ZERO = datetime(1970, 1, 1, tzinfo=timezone.utc)


def at(seconds):
    return _ZERO + timedelta(seconds=seconds)


def history(rows, *, window=2, fresh=1):
    result = ResourceHistory(window_seconds=window, fresh_seconds=fresh)
    for seconds, value, segment in rows:
        result.samples.append(ResourceSample(at(seconds), {m: value for m in ('cpu', 'gpu', 'ram', 'vram')},
                                             {'ram': value, 'vram': value}, {}, segment=segment))
    return result


class GraphSignalTests(unittest.TestCase):
    def test_step_is_time_dependent_and_memory_responds_faster(self):
        data = history([(0, 0, 0), (0.25, 100, 0), (0.85, 100, 0)])
        cpu = project_series(data, 'cpu', 20, at(1))
        ram = project_series(data, 'ram', 20, at(1), used_gib=True)
        self.assertAlmostEqual([x for x in cpu if x is not None][1], 100 * (1 - exp(-0.25 / 0.6)))
        self.assertAlmostEqual([x for x in ram if x is not None][1], 100 * (1 - exp(-1)))
        self.assertAlmostEqual([x for x in cpu if x is not None][2], 100 * (1 - exp(-0.85 / 0.6)))
        self.assertEqual([x for x in project_series(data, 'gpu', 20, at(1), mode='raw') if x is not None], [0, 100, 100])

    def test_raw_and_smooth_share_alignment_and_smooth_reduces_oscillation(self):
        data = history([(i / 10, 30 if i % 2 else 70, 0) for i in range(20)])
        before = tuple(s.percentages.copy() for s in data.samples)
        smooth = project_series(data, 'gpu', 20, at(1.95))
        raw = project_series(data, 'gpu', 20, at(1.95), mode='raw')
        self.assertEqual([v is None for v in smooth], [v is None for v in raw])
        change = lambda xs: sum(abs(b - a) for a, b in zip(xs, xs[1:]))
        self.assertLess(change(smooth), change(raw) / 2)
        self.assertEqual(tuple(s.percentages for s in data.samples), before)

    def test_repaint_within_same_bucket_does_not_shift_held_samples(self):
        data = history([(0.31, 12, 0), (0.57, 55, 0), (1.01, 70, 0)])
        for mode in ('raw', 'smooth'):
            first = project_series(data, 'cpu', 8, at(1.02), mode=mode, hold=True)
            self.assertEqual(first, project_series(data, 'cpu', 8, at(1.24), mode=mode, hold=True))
            moved = project_series(data, 'cpu', 8, at(1.25), mode=mode, hold=True)
            self.assertEqual(moved, first[1:] + (None,))

    def test_missing_gap_and_segment_reset_and_never_fill(self):
        data = history([(0.01, 25, 0), (0.21, None, 0), (0.24, 50, 0), (0.31, 50, 0),
                        (0.51, 90, 1), (1.61, 20, 1)])
        for mode in ('raw', 'smooth'):
            trace = project_series(data, 'cpu', 20, at(1.89), mode=mode, hold=True)
            self.assertEqual(trace[1], 25)
            self.assertIsNone(trace[3])  # explicit missing data remains visible in its bucket
            self.assertEqual(trace[4], 50)  # EMA reset after missing data
            self.assertIsNone(trace[5])  # hold never spans a segment break
            self.assertEqual(trace[6], 90)
            self.assertEqual(trace[7:17], (None,) * 10)  # discontinuity over freshness bound
            self.assertEqual(trace[17], 20)
            self.assertEqual(trace[18:], (None, None))  # never extend beyond last observation

    def test_linear_connections_plot_subcolumns_without_extending_before_or_after_samples(self):
        data = history([(0.01, 0, 0), (0.31, 60, 0), (0.61, 90, 0)])
        trace = project_series(data, 'cpu', 20, at(1.89), mode='raw', connect=True)
        self.assertEqual(trace[:8], (None, 0, 20, 40, 60, 70, 80, 90))
        self.assertEqual(trace[8:], (None,) * 12)
        self.assertEqual([s.percentages['cpu'] for s in data.samples], [0, 60, 90])

    def test_linear_connection_is_clipped_to_view_and_stable_until_bucket_rolls(self):
        data = history([(0.01, 0, 0), (0.61, 60, 0)])
        at_edge = project_series(data, 'cpu', 20, at(2.42), mode='raw', connect=True)
        self.assertEqual(at_edge[:3], (50, 60, None))
        self.assertEqual(at_edge, project_series(data, 'cpu', 20, at(2.49), mode='raw', connect=True))
        self.assertEqual(at_edge[1:] + (None,), project_series(data, 'cpu', 20, at(2.5), mode='raw', connect=True))

    def test_linear_connections_never_cross_invalid_or_expired_intervals(self):
        data = history([(0.01, 25, 0), (0.21, None, 0), (0.24, 50, 0), (0.31, 50, 0),
                        (0.51, 90, 1), (1.61, 20, 1), (1.81, 60, 1)])
        data.samples[-1] = replace(data.samples[-1], source='system')
        for mode in ('raw', 'smooth'):
            with self.subTest(mode=mode):
                trace = project_series(data, 'cpu', 20, at(1.89), mode=mode, connect=True)
                self.assertEqual(trace[1:7], (25, None, None, 50, None, 90))
                self.assertEqual(trace[7:17], (None,) * 10)  # expired interval
                self.assertEqual(trace[17:], (20, None, 60))  # source break

    def test_adjacent_segment_break_is_visible_and_resets_ema(self):
        data = history([(0.51, 10, 1), (0.59, 45, 1), (0.61, 80, 2)])
        trace = project_series(data, 'cpu', 20, at(1.9), hold=True)
        self.assertIsNone(trace[5])
        self.assertEqual(trace[6], 80)

    def test_does_not_include_future_sample_in_a_partial_bucket(self):
        data = history([(0.56, 20, 0), (0.62, 70, 0)])
        self.assertEqual(project_series(data, 'cpu', 8, at(0.60), mode='raw')[-1], 20)

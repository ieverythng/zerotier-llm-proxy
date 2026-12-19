import unittest
from unittest.mock import Mock

from local_stack.civilian_telemetry import PERIOD, gpu_values
from local_stack.civilian_wddm import WddmGauge, busiest_engine


def row(pid, engine, value, *, luid=2, physical=0, status=0):
    return (f'pid_{pid}_luid_0x0_0x{luid:x}_phys_{physical}_eng_{engine}_engtype_3D', status, value)


class WddmTests(unittest.TestCase):
    def test_sums_processes_per_engine_not_across_engines(self):
        rows = [row(100, 0, 25), row(101, 0, 35, status=1), row(101, 1, 50)]
        self.assertEqual(busiest_engine(rows), 60)
        self.assertEqual(busiest_engine(rows + [row(102, 0, 70)]), 100)
        self.assertEqual(busiest_engine([row(100, 0, 0)]), 0)

    def test_adapter_binding_and_ambiguity(self):
        rows = [row(100, 0, 21), row(101, 0, 83, luid=3)]
        self.assertIsNone(busiest_engine(rows))
        self.assertEqual(busiest_engine(rows, (0, 2)), 21)
        self.assertIsNone(busiest_engine(rows, (0, 4)))
        self.assertIsNone(busiest_engine(rows + [row(103, 1, 40, physical=1)], (0, 2)))

    def test_invalid_or_missing_data_is_not_zero(self):
        for rows in ([], [('unknown', 0, 0)], [row(100, 0, 30, status=9)],
                     [row(100, 0, float('nan'))], [row(100, 0, 10), row(101, 0, -1)]):
            with self.subTest(rows=rows):
                self.assertIsNone(busiest_engine(rows))

    def test_prime_failure_and_handle_cleanup(self):
        gauge = WddmGauge.__new__(WddmGauge)
        gauge.dll = dll = Mock()
        gauge.query = 1
        gauge.counter = 2
        gauge.primed = False
        dll.PdhCollectQueryData.side_effect = [0, 17, 0]
        for _ in range(3):
            self.assertIsNone(gauge.read())
        self.assertTrue(gauge.primed)
        dll.PdhGetFormattedCounterArrayW.assert_not_called()
        gauge.close()
        gauge.close()
        dll.PdhCloseQuery.assert_called_once_with(1)

    def test_display_provenance_preserves_vram_and_no_unavailable_zero(self):
        raw = dict(gpu_utilization_percent=19, free_vram_mib=800, total_vram_mib=16000)
        self.assertEqual(gpu_values(raw, 0), raw | dict(gpu_utilization_percent=0, gpu_measure='WDDM busiest engine'))
        self.assertEqual(gpu_values(raw, None), raw | dict(gpu_measure='NVML GPU busy'))
        self.assertEqual(gpu_values({'free_vram_mib': 800}, None), {'free_vram_mib': 800})
        self.assertEqual(PERIOD, 1)

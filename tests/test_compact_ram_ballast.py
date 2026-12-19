import ctypes
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'artifacts/qwen4-civilian'), *sys.path]):
    import compact_ram_ballast as ballast


class CompactRamBallastTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.blocks = []
        self._real_allocate = ballast._allocate_pages
        clock = patch.object(ballast, '_now', lambda: self.now)
        allocate = patch.object(ballast, '_allocate_pages', side_effect=self.allocate_fake)
        clock.start()
        self.alloc = allocate.start()
        self.addCleanup(clock.stop)
        self.addCleanup(allocate.stop)

    def allocate_fake(self, size):
        block = Mock()
        self.blocks.append((block, size // (1 << 20)))
        return block

    def sample(self, ram, *, vram=14962, age=0):
        self.now += 0.125
        return dict(at=self.now - age, ram_mib=ram, vram_mib=vram, unrelated='not receipt data')

    def shaper(self, sample):
        obj = ballast.Ballast(sample, min_vram_mib=14962)
        self.addCleanup(obj.close)
        return obj

    def test_each_small_step_has_a_fresh_sample_and_final_result_is_sanitized(self):
        sequence = iter((7410, 7378, 7346))

        def sample():
            value = next(sequence)
            self.assertEqual(value, 7410 - sum(mib for _, mib in self.blocks))
            return self.sample(value)

        obj = self.shaper(sample)
        self.assertEqual(obj.shape(), dict(at=100.375, ram_mib=7346, vram_mib=14962))
        self.assertEqual([mib for _, mib in self.blocks], [32, 32])
        self.assertTrue(all(not block.close.called for block, _ in self.blocks))
        with self.assertRaises(RuntimeError):
            obj.shape()
        obj.close()
        obj.close()
        for block, _ in self.blocks:
            block.close.assert_called_once_with()

    def test_window_boundaries_require_no_allocation_and_no_positive_residency_claim(self):
        for ram in (7200, 7350):
            with self.subTest(ram=ram):
                obj = self.shaper(lambda: self.sample(ram))
                self.assertEqual(obj.shape()['ram_mib'], ram)
                self.assertEqual(obj.verify(), dict(supported=False, verified=False, allocated_mib=0,
                                                    sampled_pages=0, resident_pages=0))
        self.alloc.assert_not_called()

    def test_invalid_preflight_never_allocates(self):
        for case in ('stale', 'future', 'nan', 'infinite', 'huge', 'bool', 'below_ram', 'below_vram', 'missing'):
            with self.subTest(case=case):
                def sample():
                    defaults = self.sample(7370)
                    variants = dict(stale={'at': self.now - 2.01}, future={'at': self.now + .01},
                                    nan={'ram_mib': float('nan')}, infinite={'vram_mib': float('inf')},
                                    huge={'ram_mib': 10 ** 400}, bool={'vram_mib': True},
                                    below_ram={'ram_mib': 7199.9}, below_vram={'vram_mib': 14961}, missing=None)
                    return None if variants[case] is None else {**defaults, **variants[case]}
                with self.assertRaises(RuntimeError):
                    self.shaper(sample).shape()
        self.alloc.assert_not_called()

    def test_every_later_step_rechecks_freshness_and_both_resource_floors(self):
        for case in ('stale', 'repeat', 'vram', 'ram', 'sampler_error'):
            with self.subTest(case=case):
                self.blocks.clear()
                first = self.sample(7420)

                def sample():
                    if not self.blocks:
                        return first
                    if case == 'repeat':
                        return first
                    if case == 'sampler_error':
                        raise OSError('private diagnostic')
                    return self.sample(7199 if case == 'ram' else 7388,
                                       vram=14961 if case == 'vram' else 14962,
                                       age=5 if case == 'stale' else 0)

                obj = self.shaper(sample)
                with self.assertRaises(RuntimeError) as err:
                    obj.shape()
                self.assertNotIn('private diagnostic', str(err.exception))
                self.assertEqual(len(self.blocks), 1)
                self.blocks[0][0].close.assert_called_once_with()
                self.assertEqual(obj.verify()['allocated_mib'], 0)

    def test_preflight_refuses_when_cap_cannot_reach_window(self):
        with self.assertRaises(RuntimeError):
            self.shaper(lambda: self.sample(9398.1)).shape()
        self.alloc.assert_not_called()

    def test_exact_absolute_cap_is_not_exceeded(self):
        obj = self.shaper(lambda: self.sample(9398 - sum(mib for _, mib in self.blocks)))
        self.assertEqual(obj.shape()['ram_mib'], 7350)
        self.assertEqual(sum(mib for _, mib in self.blocks), 2048)
        self.assertTrue(all(0 < mib <= 32 for _, mib in self.blocks))

    def test_dynamic_budget_caps_total_when_ram_does_not_decline(self):
        obj = self.shaper(lambda: self.sample(7351))
        with self.assertRaises(RuntimeError):
            obj.shape()
        self.assertEqual(sum(mib for _, mib in self.blocks), 151)
        for block, _ in self.blocks:
            block.close.assert_called_once_with()

    def test_allocation_error_releases_held_blocks(self):
        def allocate(size):
            if self.blocks:
                raise MemoryError
            return self.allocate_fake(size)

        self.alloc.side_effect = allocate
        obj = self.shaper(lambda: self.sample(7420))
        with self.assertRaisesRegex(RuntimeError, 'allocation failed'):
            obj.shape()
        self.blocks[0][0].close.assert_called_once_with()

    def test_close_releases_other_blocks_even_when_one_close_fails(self):
        obj = self.shaper(lambda: self.sample(7410 - sum(mib for _, mib in self.blocks)))
        obj.shape()
        self.blocks[-1][0].close.side_effect = [OSError('release failure'), None]
        with self.assertRaises(RuntimeError):
            obj.close()
        self.blocks[0][0].close.assert_called_once_with()
        obj.close()
        self.assertEqual(self.blocks[-1][0].close.call_count, 2)

    def test_page_touch_helper_uses_anonymous_mapping_and_touches_every_page(self):
        fake = Mock()
        fake.__setitem__ = Mock()
        with patch.object(ballast.mmap, 'mmap', return_value=fake) as mapping:
            page = ballast.mmap.PAGESIZE
            self.assertIs(self._real_allocate(2 * page + 1), fake)
            mapping.assert_called_once_with(-1, 2 * page + 1, access=ballast.mmap.ACCESS_WRITE)
            self.assertEqual([c.args for c in fake.__setitem__.call_args_list], [(0, 0xA5), (page, 0xA5), (2 * page, 0xA5)])

    def test_page_touch_interruption_closes_the_untracked_mapping(self):
        fake = Mock()
        fake.__setitem__ = Mock(side_effect=KeyboardInterrupt)
        with patch.object(ballast.mmap, 'mmap', return_value=fake):
            with self.assertRaises(KeyboardInterrupt):
                self._real_allocate(ballast.mmap.PAGESIZE)
        fake.close.assert_called_once_with()

    def test_sentinels_span_the_mapping_without_a_memory_read(self):
        block = object()
        page = ballast.mmap.PAGESIZE
        buf = Mock()
        with patch.object(ballast.ctypes, 'c_ubyte', buf), \
             patch.object(ballast.ctypes, 'addressof', return_value=100 * page) as address:
            self.assertEqual(ballast._sentinel_pages(block, 17 * page),
                             [i * page for i in (100, 104, 108, 112, 116)])
        buf.from_buffer.assert_called_once_with(block)
        address.assert_called_once_with(buf.from_buffer.return_value)

    def test_verify_sanitizes_and_fails_closed_for_partial_or_unavailable_evidence(self):
        obj = self.shaper(lambda: self.sample(7351 - sum(mib for _, mib in self.blocks)))
        obj.shape()
        address_sample = [4096, 8192, 12288, 16384, 20480]
        with patch.object(ballast, '_sentinel_pages', return_value=address_sample) as sentinels, \
             patch.object(ballast, '_query_resident_pages', side_effect=[5, 4, None, OSError('private'), 6, True]) as query:
            self.assertEqual(obj.verify(), dict(supported=True, verified=True, allocated_mib=26,
                                                sampled_pages=5, resident_pages=5))
            self.assertEqual(obj.verify(), dict(supported=True, verified=False, allocated_mib=26,
                                                sampled_pages=5, resident_pages=4))
            for _ in range(4):
                self.assertFalse(obj.verify()['verified'])
            self.assertEqual(sentinels.call_count, 6)
            query.assert_called_with(address_sample)
            obj.close()
            self.assertFalse(obj.verify()['verified'])
            self.assertEqual(query.call_count, 6)

    def test_win32_query_layout_and_valid_bit_without_calling_native_api(self):
        addresses = [4096, 8192, 12288]
        current = Mock(return_value=123)

        def query(handle, entries, length):
            self.assertEqual(handle, 123)
            self.assertEqual(length, len(addresses) * 2 * ctypes.sizeof(ctypes.c_void_p))
            self.assertEqual([entry.address for entry in entries], addresses)
            for entry, flags in zip(entries, (1, 2, 3)):
                entry.attributes = flags
            return 1

        fake = SimpleNamespace(GetCurrentProcess=current, K32QueryWorkingSetEx=Mock(side_effect=query))
        with patch.object(ballast.sys, 'platform', 'win32'), patch.object(ballast.ctypes, 'WinDLL', return_value=fake, create=True):
            self.assertEqual(ballast._query_resident_pages(addresses), 2)
            current.assert_called_once_with()
            fake.K32QueryWorkingSetEx.side_effect = None
            fake.K32QueryWorkingSetEx.return_value = 0
            with self.assertRaises(OSError):
                ballast._query_resident_pages(addresses)

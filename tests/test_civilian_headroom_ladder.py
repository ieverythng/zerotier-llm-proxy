from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from local_stack.civilian_headroom_ladder import next_step


class HeadroomLadderTests(unittest.TestCase):
    def setUp(self):
        self.previous = dict(at=1000, ram_mib=7500, vram_mib=15000)
        self.next = dict(at=1120, ram_mib=7600, vram_mib=15100)
        self.trial = dict(tier='Balanced', budget_mib=2048, clean_closed=True,
                          start_snapshot=self.previous.copy(), started_at=1001, closed_at=1110,
                          cases=[dict(case='ticket', correct=False), dict(case='copy', correct=True, fresh_input=190,
                                     actual_input=190,reused_input=0,actual_output=136,decode_tps=8.86)],
                          guard_reason=None, guard_samples=40, min_ram_mib=2304, min_vram_mib=1280,
                          final_ssd=dict(layer_calls=500, ring_hits=95, reads=400, read_gib=1.5, wait_s=0.1),
                          effective_ssd_experts=300, prior_effective_ssd_experts=400, pin_backoff=False)
        self.enterContext(patch('local_stack.civilian_headroom_ladder.time.time', return_value=1121))

    def ruling(self, budget=2048, tier='Balanced'):
        result = next_step(budget, self.trial, self.next, self.previous, tier=tier)
        json.dumps(result, allow_nan=False)
        return result

    def test_only_one_step_and_no_credit_for_better_startup(self):
        result = self.ruling()
        self.assertEqual((result['ruling'], result['next_budget_mib']), ('advance', 2304))
        self.assertEqual((result['projected_ram_mib'], result['projected_vram_mib']), (2048, 1280))
        self.assertEqual(self.previous, self.trial['start_snapshot'])

    def test_negative_start_deltas_and_inclusive_cushion(self):
        self.next.update(ram_mib=7244, vram_mib=14744)
        result = self.ruling()
        self.assertEqual((result['projected_ram_mib'], result['projected_vram_mib']), (1792, 1024))
        self.assertEqual(result['ruling'], 'advance')
        self.next['vram_mib'] -= 1
        self.assertEqual(self.ruling()['reason'], 'projected_headroom_below_cushion')
        self.next.update(ram_mib=7243, vram_mib=15000)
        self.assertEqual(self.ruling()['reason'], 'projected_headroom_below_cushion')

    def test_bad_next_start_cannot_advance(self):
        original = self.next.copy()
        for change in (dict(at=1118), dict(at=1122), dict(ram_mib=1000), dict(vram_mib=float('nan')),
                       dict(vram_mib=float('inf')), dict(vram_mib=None)):
            with self.subTest(change=change):
                self.next = original | change
                self.assertIsNone(self.ruling()['next_budget_mib'])

    def test_binds_prior_sample_time_and_trial_to_same_tier_and_budget(self):
        self.assertEqual(self.ruling(tier='Ultra')['reason'], 'trial_not_bound_or_unsuccessful')
        self.assertEqual(self.ruling(budget=2304)['reason'], 'trial_not_bound_or_unsuccessful')
        original = deepcopy(self.trial)
        for change in (dict(start_snapshot=self.previous | dict(ram_mib=7501)), dict(started_at=1003),
                       dict(started_at=999), dict(closed_at=1122), dict(clean_closed=False),
                       dict(cases=[dict(case='ticket', correct=True), dict(case='copy', correct=False)])):
            with self.subTest(change=change):
                self.trial = original | change
                self.assertEqual(self.ruling()['reason'], 'trial_not_bound_or_unsuccessful')

    def test_requires_complete_guard_final_and_placement_readouts(self):
        original = deepcopy(self.trial)
        for change in (dict(guard_samples=0), dict(guard_reason='fault'), dict(min_ram_mib=float('nan')),
                       dict(final_ssd=None), dict(final_ssd={'reads': 4}), dict(pin_backoff=0),
                       dict(effective_ssd_experts=None)):
            with self.subTest(change=change):
                self.trial = original | change
                self.assertEqual(self.ruling()['reason'], 'invalid_guard_or_placement_evidence')

    def test_stops_on_backoff_plateau_or_ceiling(self):
        self.trial['pin_backoff'] = True
        self.assertEqual(self.ruling()['reason'], 'pin_backoff')
        self.trial['pin_backoff'] = False
        for count in (0, 400, 450):
            self.trial['effective_ssd_experts'] = count
            self.assertEqual(self.ruling()['reason'], 'ssd_expert_plateau')
        self.trial['effective_ssd_experts'] = 300
        del self.trial['prior_effective_ssd_experts']
        self.assertEqual(self.ruling()['ruling'], 'advance')
        self.trial['budget_mib'] = 8192
        self.assertEqual(self.ruling(8192)['reason'], 'budget_ceiling')
        self.assertIsNone(self.ruling(2000)['next_budget_mib'])

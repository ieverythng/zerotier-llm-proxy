import copy
import unittest
from local_stack.civilian_comparison import compare
from local_stack.civilian_profiles import CATALOG, read_json


HOST = dict(host_id='desktop-A',gpu_id='gpu-A',driver='test-driver',platform_revision='os-A')

def receipt(depth, speed=40, ttft=2, **changes):
    src = dict(actual_input=depth,fresh_input=depth,reused_input=0,actual_output=8,
               requested_output=10000,workload_id='bakery-ticket-copy-v1',input_kind='text',
               correct=True,stop_reason='stop',min_ram_mib=1300,min_vram_mib=600,
               decode_tps=speed,prefill_tps=1000,first_token_s=ttft,**{})
    src.update(changes)
    return dict(source=src,observation={'deployment_key':'key-A'},deployment={**HOST,'engine_build':'native-A'})


class PresetComparison(unittest.TestCase):
    def setUp(self):
        self.catalog=read_json(CATALOG)
        self.catalog['profiles'][0]['preset_ids']=['qwen4-daily','inkling-long']
        self.catalog['profiles'][0]['default_preset_id']='qwen4-daily'
        self.rows={'qwen4-daily':[receipt(1000)], 'inkling-long':[receipt(800)]}

    def compare(self):
        return compare(self.catalog,'watson',HOST,lambda s:self.rows.get(s['preset_id'], []),preset_id='qwen4-daily')

    def test_orders_verified_fresh_depth_not_configured_context(self):
        ranked=self.compare()
        self.assertEqual(ranked['winner'],'qwen4-daily')  # smaller allocation, deeper measured input
        self.assertEqual(ranked['admission_status'],'not_requested')
        self.assertIsNone(ranked['rows'][0]['metrics']['vision'])
        self.rows['qwen4-daily'][0]['deployment']['gpu_id']='different'
        self.assertEqual(self.compare()['winner'],'inkling-long')

    def test_requirements_apply_on_same_depth_without_combining_best_repeats(self):
        prefs=self.catalog['profiles'][0]['preferences']
        prefs['criteria'].update(decode='require',prefill='require')
        prefs['thresholds']={'minimum_input_tokens':900}
        self.rows['qwen4-daily'] += [receipt(1000,speed=19),receipt(500,speed=120)]
        report=self.compare(); self.assertIsNone(report['winner'])
        qwen=next(r for r in report['rows'] if r['preset_id']=='qwen4-daily')
        self.assertIn('decode floor unverified',qwen['reasons']); self.assertEqual(qwen['repeats'],2)
        self.rows['qwen4-daily']=[receipt(1000,speed=20,ttft=60)]
        top=self.compare()['rows'][0]; self.assertTrue(top['eligible']);self.assertFalse(top['metrics']['decode_target_met'])
        self.rows['qwen4-daily']=[receipt(1000,speed=40,ttft=60.1)]
        self.assertIsNone(self.compare()['winner'])

    def test_ignore_all_lists_only_measured_eligible_without_fabricated_winner(self):
        prefs=self.catalog['profiles'][0]['preferences'];prefs['criteria']=dict.fromkeys(prefs['criteria'],'ignore')
        self.rows['inkling-long']=[receipt(1000,min_vram_mib=511)]
        report=self.compare();self.assertEqual(report['leaders'],[]);self.assertIsNone(report['winner'])
        self.assertEqual([r['preset_id'] for r in report['rows'] if r['eligible']],['qwen4-daily'])
        self.assertEqual(report['rows'][0]['metrics']['decode'],40)
        self.rows['qwen4-daily'].append(receipt(1000,correct=False));self.assertFalse(any(r['eligible'] for r in self.compare()['rows']))

    def test_text_never_meets_required_vision_and_unknowns_are_not_zero(self):
        self.catalog['profiles'][0]['preferences']['criteria']['vision']='require'
        self.rows['qwen4-daily']=[receipt(1000,speed=None)]
        report=self.compare();self.assertIsNone(report['winner']);self.assertTrue(all(not r['eligible'] for r in report['rows']))
        self.assertIsNone(report['rows'][0]['metrics']['decode'])

    def test_different_workload_cap_driver_or_reused_prefix_does_not_rank(self):
        self.rows['inkling-long']=[]
        for overrides in [dict(reused_input=1),dict(requested_output=512),dict(workload_id='other-task')]:
            with self.subTest(overrides=overrides):
                self.rows['qwen4-daily']=[receipt(800,**overrides)]
                self.assertIsNone(self.compare()['winner'])
        self.rows['qwen4-daily']=[receipt(1000)]; self.rows['qwen4-daily'][0]['deployment']['driver']='other'
        self.assertIsNone(self.compare()['winner'])

    def test_ties_do_not_assign_arbitrary_winner_and_reordering_changes_rank(self):
        self.rows['inkling-long']=[receipt(1000)]
        report=self.compare();self.assertEqual(len(report['leaders']),2);self.assertIsNone(report['winner'])
        self.rows['inkling-long']=[receipt(800,speed=60)]
        self.catalog['profiles'][0]['preferences']['priority_order']=['decode','input_context','prefill','vision']
        self.assertEqual(self.compare()['winner'],'inkling-long')

import unittest
from local_stack.civilian_profiles import CATALOG, preview, read_catalog
from local_stack.civilian_onboarding import DEPTH_WORKLOAD, approval, depth_plan, fixture, make_probe, run_stages
from local_stack.civilian_admission import compact_session


class DepthTests(unittest.TestCase):
    def test_exact_and_find_fit_share_ceiling_and_end_at_operator_target(self):
        sel = preview(read_catalog(CATALOG),'qwen4','qwen4-daily')
        sel['preferences']['thresholds']={'minimum_input_tokens':12000}
        self.assertEqual(depth_plan(sel,'exact'), [12000])
        stages=depth_plan(sel,'fit')
        self.assertEqual(stages,sorted(set(stages)));self.assertEqual(stages[-1],12000)
        self.assertGreater(len(stages),1);self.assertLessEqual(len(stages),8)
        self.assertEqual(sel['requested_configuration']['output_ceiling'],10000)
        self.assertNotEqual(approval(sel,'exact'),approval(sel,'fit'))

    def test_refuses_vision_and_impossible_target_without_shortening_output(self):
        c=read_catalog(CATALOG)
        with self.assertRaisesRegex(ValueError,'text only'): depth_plan(preview(c,'testing'),'fit')
        sel=preview(c,'qwen4','qwen4-daily'); sel['preferences']['thresholds']={'minimum_input_tokens':90321}
        with self.assertRaisesRegex(ValueError,'do not fit'): depth_plan(sel,'exact')

    def test_gate_failures_clamp_observed_depth_and_never_advance_again(self):
        sel=preview(read_catalog(CATALOG),'qwen4','qwen4-daily'); p=sel['preferences']
        p['criteria'].update(decode='require',prefill='require'); p['thresholds']={'minimum_input_tokens':4096}
        with self.assertRaises(ValueError): compact_session(sel)  # qualification is not chat admission
        for change in (dict(correct=False),dict(stop_reason='length'),dict(actual_output=0),dict(reused_input=10),dict(actual_input=999),
                       dict(min_ram_mib=1535),dict(min_vram_mib=895),dict(decode_tps=None),dict(first_token_s=61),RuntimeError('stale sample')):
            calls=[]; events=[]
            def run(d):
                calls.append(d)
                base=dict(fresh_input=d,actual_input=d,requested_output=10000,actual_output=2,reused_input=0,correct=True,stop_reason='stop',
                          min_ram_mib=1550,min_vram_mib=900,decode_tps=20,first_token_s=60,invocation_id='fixture')
                if d==512: return base
                if isinstance(change,Exception): raise change
                return {**base,**change}
            with self.subTest(change=change):
                self.assertEqual(run_stages(sel,'fit',run,events.append),512);self.assertEqual(calls,[512,2048])
                self.assertEqual(events[-1]['status'],'stopped');self.assertEqual(events[-1]['maximum_verified_input'],512)

    def test_unrepresentable_depth_is_refused_and_ticket_is_planted_once(self):
        with self.assertRaises(ValueError): make_probe(128,lambda text:100000)
        p=fixture(2048,1900);self.assertEqual(p.text.count(p.expected),1);self.assertNotEqual(p.expected,fixture(8192,1900).expected)

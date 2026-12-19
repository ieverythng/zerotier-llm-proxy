import copy
import json
import unittest

from local_stack.civilian_stress_verdict import compare_rows


def pair():
    rows = []
    for i,case in enumerate(('arithmetic','schedule','plain','recall-512','recall-2048','recall-7168','copy')):
        n = int(case[7:]) if case.startswith('recall-') else 100
        h = f'{i:064x}'
        rows.append(dict(case=case, workload='civilian-text-stress-v1', repeat=0, context=8192, output_ceiling=256,
                         template_input=n, actual_input=n, fresh_input=n-1, reused_input=1, actual_output=15,
                         expected_sha256=h, answer_sha256=h, prompt_sha256=h, passed=True, correct=True,
                         finish='stop', min_ram_mib=2000, min_vram_mib=2048, guard_samples_cumulative=7,
                         first_token_s=1, wall_s=2, prefill_ms=1000, decode_ms=1000, prefill_tps=100, decode_tps=20))
    b = copy.deepcopy(rows); b[-1]['decode_tps']=21; b[-2]['first_token_s']=1.1
    return rows,b


class VerdictTests(unittest.TestCase):
    def test_exact_boundaries_and_retention(self):
        a,b = pair()
        self.assertEqual(compare_rows(a,b)['ruling'],'provisional')
        b[-1]['decode_tps']=20.999; b[-2]['first_token_s']=1.10001; b[-1]['actual_output']=14
        b[0].update(answer_sha256='f'*64, passed=False, correct=False)
        self.assertEqual(set(compare_rows(a,b)['reasons']),{'copy_gain_below_5pct','deep_ttft_regression','copy_not_matched','lost_pass'})

    def test_fail_closed(self):
        for change in (lambda b:b.pop(), lambda b:b.__setitem__(1,b[0]), lambda b:b[2].update(tier='Ultra'),
                       lambda b:b[0].update(repeat=1),lambda b:b[1].update(decode_tps=float('nan')),
                       lambda b:b[1].update(min_vram_mib=895),lambda b:b[1].update(prompt_sha256='f'*64),
                       lambda b:b[1].update(fresh_input=100,reused_input=0),lambda b:b[1].update(correct=False)):
            a,b=pair(); change(b); result=compare_rows(a,b)
            self.assertEqual(result['ruling'],'insufficient_evidence'); json.dumps(result,allow_nan=False)

    def test_full_tier_identity_and_validation(self):
        a,b=pair()
        for row in a+b: row.update(tier='Balanced', repeat=1)
        self.assertEqual(compare_rows(a,b),{'ruling':'provisional','repeat':1,'reasons':[]})
        for row in b: row.update(tier='Ultra')
        self.assertEqual(compare_rows(a,b)['reasons'],['mixed_identity'])

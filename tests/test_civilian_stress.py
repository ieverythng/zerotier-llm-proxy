import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from local_stack.civilian_stress import run_stress


def physical():
    return dict(at=time.time(), ram_mib=4000, vram_mib=3000)


def fake():
    def ids(text, *, thinking):
        assert thinking is False
        return range(len(text.split()) + 8)
    def infer(text, *, cap, timeout, thinking):
        assert (cap, timeout, thinking) == (256, 180, False)
        n = len(ids(text, thinking=False))
        if 'requested ticket is ' in text:
            answer = text.split('requested ticket is ')[1].split('.')[0]
        elif '\n\n' in text:
            answer = text.split('\n\n')[1]
        else:
            answer = 'UNEXPECTED PRIVATE OUTPUT'
        return dict(text=answer, completion=8, reused=4, prompt_actual=n, prompt_ids=n, finish='stop',
                    wall_s=1, first_token_s=.4, prefill_ms=400, decode_ms=600, prefill_tps=80, decode_tps=60)
    return SimpleNamespace(context=8192, vision=False, process=SimpleNamespace(poll=lambda:None),
                           guard=SimpleNamespace(summary=lambda:(5,3800,2900,None)),
                           prompt=SimpleNamespace(ids=ids), infer=Mock(side_effect=infer))


class StressTests(unittest.TestCase):
    def test_scoring_depth_accounting_privacy_and_validation(self):
        trials = []
        for repeat in (0, 0, 1):
            rows = []; engine = fake()
            def emit(row):
                self.assertEqual(len(rows)+1, engine.infer.call_count)
                rows.append(row)
            self.assertIsNone(run_stress(engine, physical, emit, repeat=repeat))
            self.assertEqual([r['passed'] for r in rows], [False]*3+[True]*4)
            self.assertEqual([r['template_input'] for r in rows[3:6]], [512,2048,7168])
            self.assertTrue(all(r['fresh_input']+4 == r['actual_input'] == r['template_input'] for r in rows))
            self.assertNotIn('UNEXPECTED PRIVATE OUTPUT', json.dumps(rows))
            self.assertNotIn('On shelf', json.dumps(rows))
            trials.append([r['expected_sha256'] for r in rows])
        self.assertEqual(trials[0], trials[1]); self.assertTrue(all(a != b for a,b in zip(trials[0],trials[2])))

    def test_abort_without_retry(self):
        for failure in ('owner', 'memory', 'transport'):
            with self.subTest(failure=failure):
                e = fake(); orig = e.infer.side_effect
                def change(*args, **kwargs):
                    if e.infer.call_count == 2:
                        if failure == 'transport': raise TimeoutError()
                        if failure == 'owner': e.process = None
                        if failure == 'memory': e.guard.summary = lambda:(6,1100,2900,None)
                    return orig(*args, **kwargs)
                e.infer.side_effect = change; rows=[]
                with self.assertRaises((RuntimeError,TimeoutError)): run_stress(e,physical,rows.append)
                self.assertEqual((len(rows),e.infer.call_count),(1,2))

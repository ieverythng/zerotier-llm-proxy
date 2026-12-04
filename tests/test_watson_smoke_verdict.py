"""The opt-in live harness's verdict can be tested without GPU or credentials."""
from contextlib import redirect_stdout
from io import StringIO
import unittest

from tests.watson_synthetic_route_smoke import verify_result


class VerdictTests(unittest.TestCase):
    def verdict(self, answers, *, generation='test', failed=0):
        totals = dict(ingress=13, accepted=11, active=0, completed=11, failed=failed, rejected=2, cancelled=0)
        with redirect_stdout(StringIO()):
            verify_result('test', dict(generation=generation, counters=totals), dict.fromkeys(totals, 0), answers)

    def test_exact_matrix_accepted(self):
        self.verdict([True] * 9)

    def test_good_transport_does_not_mask_wrong_or_missing_answers(self):
        for answers in ([True] * 8 + [False], [True] * 8, []):
            with self.subTest(answers=answers), self.assertRaisesRegex(RuntimeError, 'Exact-answer'):
                self.verdict(answers)

    def test_good_answers_do_not_mask_transport_or_identity_changes(self):
        for adjustment in ({'generation': 'other'}, {'failed': 1}):
            with self.subTest(adjustment=adjustment), self.assertRaises(RuntimeError):
                self.verdict([True] * 9, **adjustment)

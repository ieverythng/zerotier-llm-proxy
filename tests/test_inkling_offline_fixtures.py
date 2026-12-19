"""Synthetic local requests only. No private answer keys or running service."""

import importlib.util
import json
from pathlib import Path
import unittest

from tests import inkling_stress_fixtures as fixtures


class OfflineFixtures(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('PIL'), 'requires Pillow for synthetic images')
    def test_synthetic_cases_round_trip(self):
        cases = fixtures.build_cases()
        self.assertEqual(len({case['id'] for case in cases}), 24)
        self.assertEqual(sum(case['category'] == 'vision' for case in cases), 4)
        for case in cases:
            with self.subTest(case=case['id']):
                expected = case['expected']
                calls = []
                if case['scorer'] == 'tool':
                    calls = [{'type': 'function', 'function': {
                        'name': expected['name'], 'arguments': json.dumps(expected['arguments'])}}]
                    text = ''
                else:
                    text = expected if case['scorer'] == 'text' else json.dumps(expected)
                self.assertTrue(fixtures.score(case, text, calls)[0])
                self.assertFalse(fixtures.score(case, text, calls + [{}])[0])

    def test_grader_rejects_duplicate_keys_and_invalid_values(self):
        path = Path(__file__).resolve().parents[1] / 'artifacts/inkling-matched-36/grade.py'
        spec = importlib.util.spec_from_file_location('offline_grader', path)
        grade = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(grade)
        for raw in ('{"x": 1, "x": 2}', 'NaN', 'Infinity', 'not json'):
            with self.assertRaises(ValueError):
                grade.parse(raw)
        self.assertEqual(grade.grade_map({'a': 1, 'b': 2, 'c': 3}, {'b': True, 'c': 3}),
                         {'a': 'missing', 'b': 'fail', 'c': 'pass'})

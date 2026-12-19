import os
import importlib
import re
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    fixture=importlib.import_module('depth_fixture')
    VerbatimPrompt=importlib.import_module('balanced_warm_trial').VerbatimPrompt


from bench import DATA as native_data


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class DepthFixtureTests(unittest.TestCase):
    def test_pinned_native_tokenizer_at_all_depths(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja')
        prompt=VerbatimPrompt()
        all_codes=set()
        for target in fixture.CONTEXTS:
            with self.subTest(target=target):
                text,expected,count,offsets=fixture.make_fixture(prompt,target)
                self.assertEqual(len(prompt.ids(text)),count)
                self.assertLessEqual(count,target-fixture.RESERVE)
                self.assertGreaterEqual(count,0.95*(target-fixture.RESERVE))
                self.assertEqual(count, {16384:16095,32768:32478,65536:65245,
                                         81920:80000,100352:100000,150528:150000}[target])
                header,notice=expected.split('\n\n',1)
                codes=re.findall(r'SEAL-[0-9A-F]{12}',header)
                self.assertEqual(len(set(codes)),3)
                self.assertFalse(all_codes.intersection(codes))
                all_codes.update(codes)
                for label,code,fraction in zip('ABC',codes,(.1,.5,.9)):
                    self.assertEqual(text.count(code),1)
                    self.assertIn(f'Archive seal {label}: {code}',text)
                    self.assertNotIn(code,text.split('Return the three archive seals',1)[1])
                    self.assertAlmostEqual(offsets[label]/count,fraction,delta=.02)
                self.assertEqual(notice,fixture.NOTICE)
                # Native receipt reports 124 generated; bare text re-encodes to 123.
                self.assertEqual(len(prompt.tokenizer.encode(notice,add_special_tokens=False).ids),123)
                self.assertLessEqual(len(prompt.tokenizer.encode(expected,add_special_tokens=False).ids),256)
                print(f'{target}: count={count}, seals={offsets}')

    def test_invalid_depth_is_rejected_without_tokenization(self):
        for target in (100000, True, 16384.0):
            with self.assertRaises(ValueError):
                fixture.make_fixture(None,target)

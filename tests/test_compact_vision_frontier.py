import os
import importlib
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    api = importlib.import_module('compact_vision_frontier')


from bench import DATA as native_data

history = api.bc.OUT/api.RECEIPT


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class FrontierTests(unittest.TestCase):
    def test_exact_native_target_after_measured_expansion(self):
        require_local(self, native_data/'tokenizer/tokenizer.json', native_data/'tokenizer/chat_template.jinja')
        prompt=api.VerbatimPrompt()
        for target, context in api.RUNGS.items():
            with self.subTest(target=target):
                content,seal,template=api.long_prompt(prompt,target,272)
                self.assertEqual(len(prompt.ids(content)),template)
                self.assertEqual(template+272,target)
                self.assertLessEqual(target+api.CAP+api.MARGIN,context)
                self.assertEqual(content[1]['text'].count(seal),1)

    def test_low_headroom_refused(self):
        require_local(self, history/'events.jsonl', history/'cpu-vision/engine-100352-512-1.stderr.log')
        prior,end=api.historical(api.bc.OUT/api.RECEIPT)
        with self.assertRaises(RuntimeError):
            api.startup_gate(dict(at=time.time(),ram_mib=6100,vram_mib=15000),prior,end,120832)

    def test_pixel_pair_and_long_quality_miss_retain_rates(self):
        class Prompt:
            def ids(self, content, **_):
                return [0]*(10+content[1]['text'].count(' pebble'))
        calls=[]
        def infer(content, *, image, cap, **_):
            template=len(prompt.ids(content)); calls.append((image.name,cap,image.read_bytes()))
            text={'red.png':' RED','blue.png':'BLUE'}[image.name] if cap==128 else 'wrong recall'
            return dict(text=text,prompt_ids=template,prompt_actual=template+272,completion=125 if cap>128 else 2,
                        reused=0,finish='stop',prefill_ms=100,decode_ms=200,prefill_tps=5,decode_tps=10,
                        first_token_s=.1,wall_s=.3)
        prompt=Prompt()
        engine=SimpleNamespace(context=120832,prompt=prompt,infer=infer,
            process=SimpleNamespace(poll=lambda:None),guard=SimpleNamespace(summary=lambda:(2,3000,1200,None)))
        observed=lambda:dict(at=time.time(),ram_mib=3000,vram_mib=1200)
        rows=[]
        with tempfile.TemporaryDirectory() as tmp:
            result=api.quality_suite(engine,Path(tmp),lambda stage,**row:rows.append((stage,row)),
                                     target=100000,deadline=time.monotonic()+15,sampler=observed)
        self.assertEqual([(n,c) for n,c,_ in calls],[('red.png',128),('blue.png',128),('blue.png',20000)])
        self.assertNotEqual(calls[0][2],calls[1][2])
        self.assertTrue(result['pixels_verified'])
        red=next(r for stage,r in rows if stage=='request' and r.get('case')=='pixel-red');self.assertTrue(red['correct']);self.assertFalse(red['byte_exact'])
        self.assertFalse(result['qualified'])
        self.assertEqual(result['depth']['actual_input'],100000)
        self.assertEqual(result['depth']['decode_tps'],10)

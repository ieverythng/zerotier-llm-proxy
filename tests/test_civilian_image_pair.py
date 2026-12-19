import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from local_stack.civilian_vision import IMAGE_WORKLOAD, image_probe
from local_stack.civilian_comparison import compare
from local_stack.civilian_evidence import EvidenceStore, native_trial
from local_stack.civilian_measure import measure
from local_stack.civilian_profiles import CATALOG, preview, read_json


class ImagePair(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.catalog=read_json(CATALOG);self.sel=preview(self.catalog,'testing')
        self.store=EvidenceStore(self.root/'store');self.host=dict(host_id='test',gpu_id='gpu',driver='1',platform_revision='os')

    def trial(self,case,*,answer=None,pair='1'*32,instance=None,reused=0,expanded=320):
        path=self.root/'tray.png';probe=image_probe(case,pair);path.write_bytes(probe.png)
        def infer(content,cap,image):
            self.assertEqual(content,[{'type':'image'},{'type':'text','text':probe.text}]);self.assertEqual(cap,20000)
            self.assertEqual(image.read_bytes(),probe.png)
            return dict(text=probe.expected if answer is None else answer,prompt_ids=48,prompt_actual=expanded,completion=2,reused=reused,
                        prefill_ms=800,decode_ms=28,wall_s=1,first_token_s=.8,prefill_tps=400,decode_tps=36,finish='stop')
        engine=SimpleNamespace(context=100352,chunk=512,vision=True,instance_id=instance or str(case+2)*32,process=Mock(),guard=Mock(),infer=infer,
            info='INFO engine=strata-q4-lite-serve-0 arch=qwen4exp_q4_lite backend=cuda model=Qwen4-35B-A3B-Compact.strata chunk=512 images=1 spec=off loop=0',ready='READY 100352')
        engine.process.poll.return_value=None;engine.guard.summary.return_value=(4,2400,1100,None)
        return read_json(measure(self.sel,engine=engine,artifacts=Mock(),hashes={k:'a'*64 for k in ('engine','weights','ple','template','tokenizer','vision')},
                                 host=self.host,probe_host=lambda:self.host,sample=lambda:dict(at=time.time(),ram_mib=2700,vram_mib=1190),store=self.store,
                                 build='fixture',image_case=(probe,path)))

    def report(self):return compare(self.catalog,'testing',self.host,self.store.native_rows)

    def test_constant_answer_and_mismatched_cold_instances_are_not_vision_passes(self):
        from local_stack.civilian_vision import paired_verdict
        a=self.trial(0)['source'];b=self.trial(1,answer='RED')['source']
        self.assertIs(paired_verdict([a,b]),False);self.assertIsNone(self.report()['winner'])
        for change in (dict(pair_id='a'*32),dict(instance_id=a['instance_id']),dict(invocation_id=a['invocation_id']),
                       dict(reused_input=1),dict(deployment_key='other'),dict(template_input=33)):
            self.assertIsNone(paired_verdict([a,{**b,**change}]))
        selection={**self.sel,'deployment_key':a['deployment_key']}
        for change in (dict(image_sha256='0'*64),dict(image_expansion=0),dict(image_case=1)):
            with self.assertRaises(ValueError):native_trial(selection,{**a,**change})

    def test_second_launch_not_attempted_after_memory_margin_failure(self):
        from local_stack.civilian_vision import run_pair
        trial=Mock(return_value={'min_ram_mib':1535,'min_vram_mib':1400})
        with self.assertRaisesRegex(RuntimeError,'early-abort'):run_pair(self.root,trial)
        trial.assert_called_once();self.assertFalse((self.root/'case-1').exists())

    def test_paired_cold_invocations_qualify_only_the_fixed_image_task(self):
        first=self.trial(0);self.assertIsNone(self.report()['winner']);second=self.trial(1)
        report=self.report();self.assertEqual(report['winner'],'compact-vision');self.assertEqual(report['workload_id'],IMAGE_WORKLOAD)
        self.assertEqual(report['rows'][0]['metrics']['input_context'],320);self.assertTrue(report['rows'][0]['metrics']['vision'])
        self.assertEqual(first['source']['prompt_sha256'],second['source']['prompt_sha256'])
        self.assertNotEqual(first['source']['image_sha256'],second['source']['image_sha256'])
        self.assertEqual(first['source']['template_input'],48);self.assertEqual(first['source']['image_expansion'],272)
        self.assertEqual(report['admission_status'],'not_requested')

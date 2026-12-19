import tempfile
import unittest
from pathlib import Path
from local_stack.civilian_measure import ArtifactSnapshot


class NativeMeasure(unittest.TestCase):
    def test_synthetic_trial_persists_scoped_source_and_does_not_store_answer(self):
        import time
        from types import SimpleNamespace
        from local_stack.civilian_measure import measure, QUESTION
        from local_stack.civilian_evidence import EvidenceStore
        from local_stack.civilian_profiles import CATALOG, read_json, preview
        cfg = preview(read_json(CATALOG),'qwen4','qwen4-daily')
        host = dict(host_id='test',gpu_id='gpu',driver='driver',platform_revision='platform')
        info = 'INFO engine=strata-q4-lite-serve-0 arch=qwen4exp_q4_lite backend=cuda model=Qwen4-35B-A3B-Compact.strata chunk=512 images=0 spec=off loop=0'
        def infer(text, *, cap):
            self.assertEqual((text,cap),(QUESTION,10000))
            return dict(text='incorrect PRIVATE-RAW-ANSWER',prompt_actual=224,completion=6,reused=0,prefill_ms=7,decode_ms=24,
                        wall_s=0.1,first_token_s=0.03,prefill_tps=100,decode_tps=40,finish='stop')
        engine=SimpleNamespace(context=100352,chunk=512,vision=False,info=info,ready='READY 100352',instance_id='a'*32,
                               process=SimpleNamespace(poll=lambda:None),guard=SimpleNamespace(summary=lambda:(4,2048,998,None)),infer=infer)
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'fixture';path.write_bytes(b'fixture'); files=ArtifactSnapshot({k:path for k in ('engine','weights','ple','tokenizer','template')})
            store=EvidenceStore(Path(temp)/'history')
            options=dict(engine=engine,artifacts=files,hashes=files.hashes(),host=host,probe_host=lambda:host,
                         sample=lambda:{'at':time.time(),'ram_mib':2080,'vram_mib':1024},store=store,build='test')
            target=measure(cfg,**options);receipt=read_json(target);src=receipt['source']
            self.assertEqual((src['guard_samples'],src['requested_output'],src['actual_output'],src['fresh_input'],src['correct']), (4,10000,6,224,False))
            self.assertNotIn('PRIVATE-RAW-ANSWER',target.read_text());self.assertNotIn(QUESTION,target.read_text())
            sel=preview(read_json(CATALOG),'qwen4','qwen4-daily',deployment=receipt['deployment'])
            self.assertEqual(store.history(sel,receipt['deployment']),[receipt['observation']])
            historic=store.recent_native(cfg)
            self.assertEqual(historic[0]['source']['invocation_id'],src['invocation_id'])
            self.assertEqual(store.recent_native(preview(read_json(CATALOG),'testing')),[])
            self.assertIsNone(cfg['deployment_key']); self.assertEqual(cfg['fit_status'],'unknown')
            engine.guard.summary=lambda:(0,2048,998,None)
            with self.assertRaises(ValueError):measure(cfg,**options)
            self.assertEqual(len(list((Path(temp)/'history').rglob('*.json'))),1)
            engine.guard.summary=lambda:(4,2048,998,None)
            engine.infer=lambda text,cap:{**infer(text,cap=cap),'text':'','completion':0,'decode_tps':None,'first_token_s':None}
            empty=read_json(measure(cfg,**options))['observation']
            from local_stack.civilian_onboarding import fixture, DEPTH_WORKLOAD
            from local_stack.civilian_comparison import compare
            probe=fixture(2048,1987)
            def depth_result(text,cap):
                self.assertEqual(text,probe.text)
                return {**infer(QUESTION,cap=cap),'text':probe.expected,'prompt_actual':2048}
            engine.infer=depth_result
            depth_receipt=read_json(measure(cfg,probe=probe,**options)); self.assertTrue(depth_receipt['observation']['correct'])
            report=compare(read_json(CATALOG),'qwen4',host,store.native_rows,depth_trials=True)
            self.assertEqual((report['workload_id'],report['winner'],report['rows'][0]['metrics']['input_context']),(DEPTH_WORKLOAD,'qwen4-daily',2048))
            from local_stack.civilian_evidence import native_trial
            src=depth_receipt['source']
            with self.assertRaises(ValueError): native_trial({**cfg,'deployment_key':src['deployment_key']},{**src,'fixture_words':2000})
            self.assertIsNone(empty['first_token_s']);self.assertIsNone(empty['decode_tps']); self.assertFalse(empty['correct'])

    def test_hashes_actual_bytes_and_refuses_changed_inputs(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'weights'; path.write_bytes(b'old weights')
            snapshot = ArtifactSnapshot({'weights':path})
            self.assertEqual(snapshot.hashes()['weights'], hashlib.sha256(b'old weights').hexdigest())
            path.write_bytes(b'different weights')
            with self.assertRaises(ValueError): snapshot.check()

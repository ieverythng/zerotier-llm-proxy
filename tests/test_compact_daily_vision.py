import os
import importlib
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys,'path',[str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'),*sys.path]):
    api=importlib.import_module('compact_daily_vision')


def receipt_files(target, driver=None):
    when = api._RECEIPTS[target][0]
    stamp = api._DRIVER_RECEIPTS.get((target,driver), ('20261208-'+when, None))[0]
    folder = api.f.bc.OUT/f'compact-frontier-{stamp}Z'
    return (folder/'events.jsonl', folder/f'engine-{api.f.RUNGS[target]}-512-1.stderr.log')


history = api.f.bc.OUT/api.f.RECEIPT


def require_local(test, *paths):
    if os.environ.get('WATSON_TEST_LOCAL_EVIDENCE') != '1' or not all(p.is_file() for p in paths):
        test.skipTest('Local-only: opt in with WATSON_TEST_LOCAL_EVIDENCE=1 and stage the original private inputs.')


class DailyTests(unittest.TestCase):
    def test_driver_mismatch_refused_before_scanning_weights(self):
        require_local(self, *receipt_files(175000))
        bc = api.f.bc
        with patch.object(bc, 'host_facts', return_value={'driver':'not-qualified'}), \
             patch.object(bc, 'StackLifecycle'), patch.object(bc, 'require_stopped'), \
             patch.object(api.f, 'startup_gate'), patch.object(bc, 'sample'), \
             patch.object(bc, 'ArtifactSnapshot') as snapshot:
            with self.assertRaisesRegex(ValueError, 'host or native runtime'):
                with api.daily_session(175000):
                    self.fail('unexpected launch')
            snapshot.assert_not_called()

    def test_existing_closed_receipts(self):
        require_local(self, *(p for target in api.f.RUNGS for p in receipt_files(target)))
        for target in api.f.RUNGS:
            with self.subTest(target=target):
                plan,paths,pins=api.receipt(target)
                self.assertEqual(plan['target_input'],target)
                self.assertEqual(set(paths),set(pins))

    def test_driver_lookup_is_not_host_authorization(self):
        require_local(self, *(p for t,d in [(175000, "621.24"), *api._DRIVER_RECEIPTS] for p in receipt_files(t,d)))
        for target,driver in [(175000,'621.24'), *api._DRIVER_RECEIPTS]:
            plan,paths,pins=api.receipt(target,driver=driver)
            self.assertEqual(plan['host']['driver'],driver)
            self.assertEqual(api.qualified_receipt(target,plan['host']), (plan,paths,pins))
            for key in ('host_id','platform_revision','gpu_id','driver'):
                with self.subTest(key=key,driver=driver),self.assertRaisesRegex(ValueError,'host or native runtime'):
                    api.qualified_receipt(target,{**plan['host'],key:'changed'})

    def test_refuse_driver_change_during_artifact_scan(self):
        require_local(self, *receipt_files(175000), history/'events.jsonl', history/'cpu-vision/engine-100352-512-1.stderr.log')
        bc=api.f.bc
        host=api.receipt(175000)[0]['host']
        with patch.object(bc, 'host_facts', side_effect=[host, {**host,'driver':'changed'}]), \
             patch.object(bc, 'StackLifecycle'), patch.object(bc, 'require_stopped'), \
             patch.object(api.f, 'startup_gate'), patch.object(bc, 'sample'), \
             patch.object(api, 'verified_artifacts') as snapshot, patch.object(api.f,'FrontierEngine') as engine:
            with self.assertRaisesRegex(ValueError,'host or native runtime'):
                with api.daily_session(175000): self.fail('unexpected launch')
            snapshot.assert_called_once()
            engine.assert_not_called()

    def test_bad_inventory_or_runtime_never_reads_large_weights(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths={k:Path(tmp)/k for k in ('runtime.dll','Compact','ple','vision')}
            for k,p in paths.items(): p.write_bytes(k.encode())
            pins={k:api.f.sha(k.encode()) for k in paths}
            original=Path.open
            scanned=[]
            def tracked(path,*args,**kwargs):
                scanned.append(path.name)
                return original(path,*args,**kwargs)
            with patch.object(Path,'open',tracked):
                with self.assertRaisesRegex(ValueError,'host or native runtime'):
                    api.verified_artifacts(paths,{**pins,'missing.dll':'bad'})
                self.assertEqual(scanned,[])
                with self.assertRaisesRegex(ValueError,'host or native runtime'):
                    api.verified_artifacts(paths,{**pins,'runtime.dll':'bad'})
                self.assertEqual(scanned,['runtime.dll'])
                scanned.clear()
                files=api.verified_artifacts(paths,pins)
                self.assertCountEqual(scanned,paths)
            paths['Compact'].write_bytes(b'changed')
            with self.assertRaises(ValueError): files.check()

    def test_normalizes_fixed_png_and_rejects_wrong_dimensions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'picked.png'
            path.write_bytes(api.f.color_png((255,0,0)))
            raw=api.normalize_png(path)
            self.assertTrue(raw.startswith(b'\x89PNG'))
            api.Image.new('RGB',(129,128)).save(path)
            with self.assertRaises(ValueError):api.normalize_png(path)

    def test_prospective_expansion_and_native_mismatch(self):
        worker=SimpleNamespace(context=120832,prompt=SimpleNamespace(ids=lambda *a,**k:[0]*90),
            process=SimpleNamespace(poll=lambda:None),guard=SimpleNamespace(summary=lambda:(5,3000,1200,None)),
            infer=Mock(return_value=dict(prompt_ids=90,prompt_actual=104,reused=0,completion=5,finish='stop')))
        sample=lambda:dict(at=time.time(),ram_mib=3000,vram_mib=1200)
        with tempfile.TemporaryDirectory() as tmp:
            session=api.DailySession(worker,Path(tmp),100,time.monotonic()+15,sample)
            with self.assertRaises(ValueError):session._ask('fixture',b'pixels',128)
            worker.infer.assert_not_called()
            self.assertFalse(session.faulted)
            session.target=105
            with self.assertRaises(RuntimeError):session._ask('fixture',b'pixels',128)
            self.assertTrue(session.faulted)
            with self.assertRaises(RuntimeError):session.ask('another request')
            self.assertEqual(worker.infer.call_count,1)

    def test_cold_pixel_smoke_requires_distinct_answers(self):
        session=Mock();session._ask.side_effect=[dict(text='RED',finish='stop'),dict(text='BLUE',finish='stop')]
        api.pixel_smoke(session)
        a,b=[call.args for call in session._ask.call_args_list]
        self.assertEqual(a[0],b[0]); self.assertNotEqual(a[1],b[1])
        session._ask.side_effect=None;session._ask.return_value=dict(text='RED',finish='stop')
        with self.assertRaises(RuntimeError):api.pixel_smoke(session)

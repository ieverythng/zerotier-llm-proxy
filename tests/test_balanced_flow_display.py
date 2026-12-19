import importlib.util,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from local_stack import civilian_balanced_deck as d

p=Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian/balanced_flow.py'
spec=importlib.util.spec_from_file_location('bf',p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class FlowTest(unittest.TestCase):
    def test_only_completed_verified_public_requests_count(self):
        with tempfile.TemporaryDirectory() as folder:
            a=m.Activity(Path(folder),'g','i'); read=lambda:json.loads(a.file.read_text())
            with a.operation('active'): pass
            self.assertFalse(a.file.exists());a.start()
            with a.operation('active'):
                self.assertTrue(read()['active']);self.assertFalse(read()['native_active'])
                with a.operation('native_active'):self.assertTrue(read()['native_active'])
            self.assertEqual(read()['completed'],1)
            with self.assertRaises(RuntimeError),a.operation('active'):raise RuntimeError('private')
            self.assertFalse(read()['active']);self.assertEqual(read()['completed'],1);self.assertNotIn('private',a.file.read_text())
    def test_reject_stale_mismatched_or_malformed_flow_without_losing_owner(self):
        base={'generation':'g','instance':'i','observed_at':100,'completed':0,'active':True,'native_active':True,'last_done_at':None}
        with patch.object(d,'_owner',return_value=('g',1,{},'i')),patch.object(d.time,'time',return_value=102):
            for changed in ({'generation':'other'},{'instance':'other'},{'observed_at':92},{'observed_at':104},{'completed':-1},{'active':'yes'}):
                with patch.object(d,'_local_file',return_value=json.dumps(base|changed)):
                    self.assertEqual(d.observation(),(True,None))
            with patch.object(d,'_local_file',return_value=json.dumps(base)):
                self.assertTrue(d.observation()[1]['native_active'])

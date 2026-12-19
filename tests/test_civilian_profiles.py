import copy
import unittest
from local_stack.civilian_profiles import CATALOG, observation, preview, read_json


class OperatorProfiles(unittest.TestCase):
    def setUp(self):
        self.catalog = read_json(CATALOG)
        self.deploy = dict(host_id='desktop-A', gpu_id='gpu-A', driver='test-driver', engine_build='test-build', platform_revision='win-test', effective_settings={'chunk':512,'slots':1},artifact_hashes={key:'0'*64 for key in ('engine','weights','ple','tokenizer','template','vision')})

    def select(self,owner='watson',preset=None,**kwargs):
        return preview(self.catalog,owner,preset,**kwargs)

    def test_workspace_chooses_default_without_reserved_hardware(self):
        s=self.select(); self.assertEqual((s['preset_id'],s['selection'],s['fit_status'],s['admission_status']),('inkling-classic-150k','default','unknown','not_requested'))
        self.assertEqual(self.select('testing')['preset_id'],'compact-vision')

    def test_inkling_profiles_select_distinct_registered_builds(self):
        classic,v31=self.select('inkling-classic'),self.select('inkling-v31')
        for selected,ref in ((classic,'inkling2-mini-long'),(v31,'inkling2-mini-v31')):
            cfg=selected['requested_configuration']
            self.assertEqual((cfg['registered_model_ref'],cfg['context_positions'],cfg['output_ceiling'],cfg['vision_mode']),
                             (ref,150016,10000,'cpu'))
        self.assertNotEqual(classic['configuration_id'],v31['configuration_id'])
        with self.assertRaises(ValueError): self.select('watson','inkling-long')
        self.assertEqual(self.catalog['profiles'][0]['preset_ids'], ['inkling2-unbound-fast','inkling-classic-150k','compact-stock-managed'])
        daily=self.select('watson','compact-stock-managed')['requested_configuration']
        self.assertEqual((daily['registered_model_ref'],daily['backend_kind'],daily['context_positions'],daily['output_ceiling'],daily['vision_mode']),
                         ('qwen4-compact-stock','compact-loopback',195584,20000,'cpu'))
        wide = self.select(context=200192)
        self.assertEqual(wide['preset_id'], classic['preset_id'])
        self.assertNotEqual(wide['configuration_id'], classic['configuration_id'])
        for profile,context in (('watson',175104),('inkling-v31',131072)):
            self.assertEqual(self.select(profile,context=context)['requested_configuration']['context_positions'],context)
        for profile, context in (('watson',175105),('inkling-v31',200192),('inkling-v31',131073),('watson',True)):
            with self.assertRaises(ValueError): self.select(profile,context=context)

    def test_named_preset_can_be_shared_without_sharing_preferences(self):
        a=self.select('qwen4','qwen4-daily');b=self.select('testing','qwen4-daily');self.assertEqual(a['configuration_id'],b['configuration_id']);self.assertNotEqual(a['preferences'],b['preferences'])

    def test_repo_profiles_do_not_activate_from_current_directory(self):
        with self.assertRaises(ValueError):self.select('repo-notes')
        with self.assertRaises(ValueError):self.select('repo-notes',repository='other')
        self.assertEqual(self.select('repo-notes',repository='notes')['preset_id'],'qwen4-daily')

    def test_foreign_preset_is_not_a_fallback(self):
        with self.assertRaises(ValueError):self.select('watson','compact-vision')

    def test_history_is_specific_to_hardware_backend_build_and_effective_settings(self):
        s=self.select(deployment=self.deploy);o=observation(s,workload_id='paper-receipt',source_sha256='1'*64,actual_input=231,actual_output=17,correct=True,min_ram_mib=1877,min_vram_mib=899,prefill_tps=100,decode_tps=41,first_token_s=2.5,stop_reason='eos');
        same=self.select(deployment=self.deploy,observations=[o]);self.assertEqual(same['fit_status'],'historical_only');self.assertEqual(same['admission_status'],'not_requested');self.assertEqual(same['observations'][0]['actual_output'],17)
        for k,v in [('gpu_id','gpu-B'),('driver','new'),('engine_build','new'),('effective_settings',{'chunk':256}),('artifact_hashes',{**self.deploy['artifact_hashes'],'ple':'9'*64})]:
            with self.subTest(key=k):self.assertEqual(self.select(deployment={**self.deploy,k:v},observations=[o])['fit_status'],'unknown')
        next(row for row in self.catalog['presets'] if row['preset_id']==s['preset_id'])['decoding']['temperature']=0.4
        self.assertEqual(self.select(deployment=self.deploy,observations=[o])['fit_status'],'unknown')

    def test_observation_cannot_exceed_declared_budget_or_manufacture_hardware(self):
        args=dict(workload_id='q',source_sha256='1'*64,actual_input=200000,actual_output=999,correct=True,min_ram_mib=1800,min_vram_mib=800,prefill_tps=100,decode_tps=40,first_token_s=2,stop_reason='eos');
        with self.assertRaises(ValueError):observation(self.select(),**args)
        with self.assertRaises(ValueError):observation(self.select(deployment=self.deploy),**args)

    def test_does_not_accept_boolean_budget_or_loader_flags(self):
        for field,value in [('output_ceiling',True),('command','other.exe')]:
            doc=copy.deepcopy(self.catalog);doc['presets'][0][field]=value
            with self.assertRaises(ValueError):preview(doc,'watson')

    def test_receipt_is_durable_idempotent_and_rechecked_against_deployment(self):
        from tempfile import TemporaryDirectory
        from local_stack.civilian_evidence import EvidenceStore
        s=self.select(deployment=self.deploy)
        trial=dict(workload_id='paper-receipt',source_sha256='1'*64,actual_input=231,actual_output=17,correct=True,min_ram_mib=1877,min_vram_mib=899,prefill_tps=100,decode_tps=41,first_token_s=2.5,stop_reason='eos')
        with TemporaryDirectory() as directory:
            store=EvidenceStore(directory); target=store.record(s,self.deploy,**trial)
            self.assertEqual(target,store.record(s,self.deploy,**trial))
            historic=EvidenceStore(directory).history(s,self.deploy);self.assertEqual(len(historic),1)
            other={**self.deploy,'gpu_id':'gpu-B'}
            self.assertEqual(store.history(self.select(deployment=other),other),[])
            target.write_text(target.read_text().replace('1877','1023'))
            with self.assertRaises(ValueError):store.history(s,self.deploy)

    def test_vision_requires_matching_side_file(self):
        self.deploy['artifact_hashes'].pop('vision')
        with self.assertRaises(ValueError):self.select('testing',deployment=self.deploy)

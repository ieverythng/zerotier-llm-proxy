import tempfile
import unittest
from pathlib import Path

from local_stack.civilian_personal import PersonalCatalog, edit_dialog, revise
from local_stack.civilian_deck import RelayDeck
from local_stack.civilian_profiles import CATALOG, preview, read_catalog


class PersonalPreferences(unittest.TestCase):
    def test_change_default_is_not_a_shared_preset_edit_or_an_admission(self):
        base=read_catalog(CATALOG)
        changed=revise(base,'watson','compact-stock-managed',default='compact-stock-managed')
        self.assertEqual(preview(changed,'watson')['preset_id'],'compact-stock-managed')
        self.assertEqual(preview(base,'watson')['preset_id'],'inkling-classic-150k')
        self.assertEqual(base['presets'],changed['presets'])
        self.assertEqual(preview(changed,'testing'),preview(base,'testing'))
        self.assertEqual(preview(changed,'watson')['admission_status'],'not_requested')

    def test_variant_reopens_as_a_distinct_configuration_without_inheriting_fit(self):
        base=read_catalog(CATALOG)
        with tempfile.TemporaryDirectory() as temp:
            store=PersonalCatalog.for_runtime(temp)
            self.assertEqual(store.latest(),CATALOG);self.assertFalse(store.directory.exists())
            deck=RelayDeck(base,profile='qwen4',preset='qwen4-daily',personal=store)
            def run(answers):
                inputs=iter(answers);return edit_dialog(deck,store,lambda _:next(inputs),lambda _:None)
            args=['3','watson-20k','','20000','y']
            self.assertIsNone(run([*args,'cancel']));self.assertFalse(store.directory.exists())
            path,edited,_=run([*args,'SAVE'])
            self.assertEqual(path,store.latest());self.assertEqual(edited,read_catalog(path))
            old=preview(base,'qwen4','qwen4-daily');new=preview(read_catalog(path),'qwen4')
            self.assertNotEqual(old['configuration_id'],new['configuration_id']);self.assertEqual(new['fit_status'],'unknown')
            self.assertEqual(new['requested_configuration']['output_ceiling'],20000);self.assertIsNone(new['deployment_key'])
            self.assertEqual(preview(edited,'testing','qwen4-daily')['configuration_id'],old['configuration_id'])
            self.assertEqual(new['preset_id'],'watson-20k')
            with self.assertRaises(ValueError):run([*args,'SAVE'])  # stale editor cannot replace revision 1
            self.assertEqual(list(store.directory.iterdir()),[path])

    def test_priority_policy_and_all_ignore_survive_reopening_without_changing_request(self):
        base=read_catalog(CATALOG)
        with tempfile.TemporaryDirectory() as temp:
            store=PersonalCatalog.for_runtime(temp);deck=RelayDeck(base,personal=store)
            answers=iter(['2','vision,decode,input_context,prefill',*(['ignore']*4),'12000','22','45','55','SAVE'])
            path,_,_=edit_dialog(deck,store,lambda _:next(answers),lambda _:None)
            before=preview(base,'watson');after=preview(read_catalog(path),'watson')
            self.assertEqual(before['configuration_id'],after['configuration_id']);prefs=after['preferences']
            self.assertEqual(set(prefs['criteria'].values()),{'ignore'});self.assertEqual(prefs['priority_order'][0],'vision')
            self.assertEqual(prefs['thresholds'],dict(minimum_input_tokens=12000,minimum_decode_tps=22,target_decode_tps=45,maximum_first_token_s=55))

    def test_bad_repo_scope_invalid_cap_and_duplicate_names_are_rejected(self):
        base=read_catalog(CATALOG)
        with self.assertRaises(ValueError):revise(base,'repo-notes','qwen4-daily',repository='other')
        for variant in [('existing-too-large',8192,8192),('qwen4-daily',8192,4000),('../alias',8192,2000)]:
            with self.assertRaises(ValueError):revise(base,'qwen4','qwen4-daily',variant=variant)

    def test_two_competing_publications_create_exactly_one_complete_revision(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        import os
        base=read_catalog(CATALOG)
        with tempfile.TemporaryDirectory() as temp:
            store=PersonalCatalog.for_runtime(temp);gate=Barrier(2);link=os.link
            def race(source,target):
                gate.wait(timeout=10);return link(source,target)
            def save(name):
                candidate=revise(base,'qwen4','qwen4-daily',variant=(name,100352,16000),default=name)
                try: return store.save(CATALOG,base,candidate,profile='qwen4')
                except ValueError: return None
            with patch('local_stack.civilian_personal.os.link',side_effect=race), ThreadPoolExecutor(2) as pool:
                results=list(pool.map(save,['version-a','version-b']))
            self.assertEqual(results.count(None),1);self.assertEqual(len(list(store.directory.iterdir())),1)
            self.assertIn(preview(read_catalog(store.latest()),'qwen4')['preset_id'],('version-a','version-b'))

import importlib
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'artifacts/qwen4-civilian'), *sys.path]):
    mixed = importlib.import_module('balanced_mixed_mode')


class MixedModeTests(unittest.TestCase):
    def test_owner_marker_is_explicit_generation_bound_and_consumed(self):
        inherited={mixed.MARKER.lower():'stale','KEEP':'1'}
        self.assertEqual(mixed.owner_environment(inherited,'g',False),{'KEEP':'1'})
        child = mixed.owner_environment(inherited,'g',True)
        self.assertTrue(mixed.consume_marker(child,'g'))
        self.assertEqual(child,{'KEEP':'1'})
        self.assertFalse(mixed.consume_marker(child,'g'))
        with self.assertRaises(ValueError):
            mixed.consume_marker(mixed.owner_environment(inherited,'other',True),'g')

    def test_projection_never_relaxes_extra_host_cushion(self):
        source={'budget_mib':3328}
        project=Mock(side_effect=[{'projected_ram_mib':2047},{'projected_ram_mib':2048}])
        with self.assertRaises(RuntimeError):
            mixed.project_mixed(project,source,'sample')
        self.assertEqual(mixed.project_mixed(project,source,'sample')['projected_ram_mib'],2048)

    def test_readonly_clone_has_blocked_native_write_target(self):
        evidence=mixed.MixedEvidence(b'fixture',300,(),(),1,2,3,2000,1100)
        with tempfile.TemporaryDirectory() as tmp:
            clone=evidence.create_clone(Path(tmp))
            self.assertTrue(clone.with_name('routing.usage.tmp').is_dir())
            evidence.check_clone(clone)
            clone.chmod(stat.S_IWRITE|stat.S_IREAD)
            with self.assertRaises(RuntimeError): evidence.check_clone(clone)

    def test_native_mixed_verification_rejects_unqualified_counts(self):
        fixture=mixed.MixedEvidence(b'fixture',300,((512,4992,10240),),(4992,9320),4992,1526,3722,2600,1900)
        with tempfile.TemporaryDirectory() as tmp:
            clone=fixture.create_clone(Path(tmp))
            raw=(f'q4lite tier: the placement starts from the usage profile {clone} (300 tokens)\n'
                 'q4lite tier: slab size classes (bytes: on the card / all): 512: 4992 / 10240;\n'
                 'q4lite tier: 3722 experts (36.3 %) stay in the model file (RAM budget 3328 MiB): '
                 'read through a pinned ring of 256 slots when a layer selects them\n'
                 'tier: 4992 of 9320 chunks of experts on the card (40 % of the experts), 0 chunks given to the KV, '
                 '0 taken back; SSD tier: 0 layer calls, 0 ring hits\n').encode()
            worker=SimpleNamespace(info='INFO vram_experts=4992')
            self.assertEqual(fixture.check_native(worker,raw,clone)['pinned_experts'],1526)
            for log in (raw.replace(b'3722',b'3723'),raw.replace(b'4992 of',b'4993 of'),
                        raw+b'could not pin RAM',raw.replace(b'(300 tokens)',b'(301 tokens)')):
                with self.assertRaises((ValueError,RuntimeError)):
                    fixture.check_native(worker,log,clone)

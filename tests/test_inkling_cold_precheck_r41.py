from pathlib import Path
from types import SimpleNamespace
import os
import unittest
from unittest.mock import Mock, patch

from local_stack import runtime
from local_stack.registry import StackError


class InklingColdPrecheck(unittest.TestCase):
    def start(self, startup_snapshot, native_snapshot):
        model = {'id': 'inkling2-mini-long'}
        stack = SimpleNamespace(_listener_present=lambda: False, wide_fault=False,
                                supervisor_generation='fixture', registry_path=Path('config/models.json'),
                                _telemetry_gate=Mock(return_value=startup_snapshot), spawn=Mock())
        sampler = Mock()
        sampler.sample.return_value = native_snapshot
        verify = Mock()
        with (patch.dict(os.environ, {'LLAMA_CPP_API_KEY': 'fixture'}),
              patch.object(runtime.wide, 'recipe', return_value=model),
              patch.object(runtime.wide, 'enroll', return_value=(verify, Mock(return_value=sampler), Mock())) as enroll):
            with self.assertRaisesRegex(StackError, 'physical reserve refused') as caught:
                runtime.ModelRuntime._start(stack, model, 200192)
        self.assertEqual(caught.exception.status, 503)
        stack._telemetry_gate.assert_called_once_with(model, startup=True)
        stack.spawn.assert_not_called()
        verify.assert_not_called()
        return enroll, sampler

    def test_insufficient_startup_snapshot_skips_artifact_enrollment(self):
        for snapshot in ({'available_ram_gib': 3.8, 'free_vram_mib': 16000},
                         {'available_ram_gib': 5.0, 'free_vram_mib': 15196}):
            with self.subTest(snapshot=snapshot):
                enroll, sampler = self.start(snapshot, {'ram_gib': 1.0, 'gpu_free_mib': 0})
                enroll.assert_not_called()
                sampler.sample.assert_not_called()

    def test_passing_startup_snapshot_still_requires_fresh_native_sample(self):
        enroll, sampler = self.start({'available_ram_gib': 5.0, 'free_vram_mib': 16000},
                                     {'ram_gib': 3.8, 'gpu_free_mib': 16000})
        enroll.assert_called_once()
        sampler.sample.assert_called_once_with()
        sampler.close.assert_called_once_with()

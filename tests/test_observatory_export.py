import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from local_stack.observatory_export import NAME, export


class ExportTests(unittest.TestCase):
    def test_only_allowlisted_capture_is_written_and_failure_preserves_it(self):
        source = Mock()
        source.status.return_value = {'active_model': 'orchard', 'context': 1024, 'last_error': 'private-marker',
                                      'arbitrary': 'private-marker', 'resources': {'private': 'private-marker'}}
        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / 'snapshots'
            target = export(source, directory)
            self.assertEqual(target.name, NAME)
            original = target.read_bytes()
            self.assertNotIn(b'private-marker', original)
            self.assertIn('captured_at', json.loads(original))
            source.status.side_effect = ValueError('unavailable')
            with self.assertRaises(ValueError):
                export(source, directory)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(directory.iterdir()), [target])

    def test_replacement_is_atomic_and_does_not_accumulate_old_captures(self):
        source = Mock()
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source.status.return_value = {'context': 42}
            target = export(source, directory)
            source.status.return_value = {'context': 84}
            with patch('local_stack.observatory_export.os.replace', side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    export(source, directory)
            self.assertEqual(json.loads(target.read_text())['context'], 42)
            export(source, directory)
            self.assertEqual(json.loads(target.read_text())['context'], 84)
            self.assertEqual(list(directory.iterdir()), [target])

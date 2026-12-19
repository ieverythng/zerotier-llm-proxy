from pathlib import Path
from types import SimpleNamespace
import os
import stat
import tempfile
import unittest

from scripts.windows.local_model_storage import inventory, linked, measure


class StorageTests(unittest.TestCase):
    def test_inventory_excludes_unrelated_models_and_shared_hardlinks_from_single_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / 'models'
            pi = models / 'watson-r43' / 'pi'
            pi.mkdir(parents=True)
            (models / 'not-a-trial').write_bytes(b'other')
            (pi / 'weights').write_bytes(b'123456')
            cache = root / 'shared'
            cache.write_bytes(b'123')
            os.link(cache, pi / 'also-in-cache')
            result = inventory(root, models)
            self.assertEqual(len(result['folders']), 1)
            item = result['folders'][0]
            self.assertEqual((item['logical_bytes'], item['single_link_bytes']), (9, 6))
            self.assertEqual((item['files'], item['errors']), (2, 0))
            self.assertTrue(cache.exists())

    def test_skip_reparse_points_even_when_they_look_like_directories(self):
        info = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        self.assertTrue(linked(info))

    def test_missing_folder_counts_error_without_creating_anything(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'not-present'
            self.assertEqual(measure(path)['errors'], 1)
            self.assertFalse(path.exists())

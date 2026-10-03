import tempfile
import unittest
from pathlib import Path
from omapill.downloads import Downloads
class DownloadTests(unittest.TestCase):
    def test_partial_then_rename(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); tracker=Downloads(root); source=root/'file.zip.crdownload'
            source.write_bytes(b'abc'); rows, done=tracker.scan()
            self.assertIsNone(rows[0]['total']); self.assertEqual(done, [])
            target=source.with_suffix(''); source.rename(target)
            rows,done=tracker.scan(); self.assertEqual(done,[str(target)]); self.assertEqual(rows,[])
    def test_removed_partial_is_not_completion(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); tracker=Downloads(root); source=root/'file.part'
            source.write_bytes(b'abc'); tracker.scan(); source.unlink()
            self.assertEqual(tracker.scan(), ([],[]))

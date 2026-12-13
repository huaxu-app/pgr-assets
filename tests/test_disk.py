import os
import tempfile
import unittest
from pathlib import Path

from pgr_assets.disk import write_bytes


class WriteBytesTest(unittest.TestCase):
    def test_replaces_the_target_instead_of_truncating_it(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "dest"
            dest.write_bytes(b"old")
            sibling = Path(tmpdir) / "sibling"
            os.link(dest, sibling)

            write_bytes(str(dest), b"new")

            self.assertEqual(b"new", dest.read_bytes())
            # The dedup hardlink must keep the content it was linked against
            self.assertEqual(b"old", sibling.read_bytes())
            self.assertEqual(
                ["dest", "sibling"], sorted(p.name for p in Path(tmpdir).iterdir())
            )

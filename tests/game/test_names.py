import os
import shutil
import tempfile
import unittest

from pgr_assets.game.names import NameList


class NameListTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.names = NameList(self.home)

    def test_reads_nothing_before_the_first_name(self):
        self.assertEqual(set(), self.names.read())

    def test_keeps_names_across_appends(self):
        with self.names.append() as add:
            add("assets/product/a.ab")
        with self.names.append() as add:
            add("xfashion_6000104.ab")

        self.assertEqual(
            {"assets/product/a.ab", "xfashion_6000104.ab"}, self.names.read()
        )

    def test_a_torn_line_does_not_swallow_the_next_name(self):
        with open(os.path.join(self.home, "names"), "w") as handle:
            handle.write("assets/product/a.ab\nassets/prod")

        with self.names.append() as add:
            add("assets/product/b.ab")

        self.assertIn("assets/product/b.ab", self.names.read())

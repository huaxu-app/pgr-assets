import unittest

from pgr_assets.game.matrix import FileInfo, Index
from pgr_assets.game.origins import locate_install, resolve_roots

APP = "com.kurogame.punishing.grayraven.en"

CLIENTS = {
    "100": {"KuroGameIdentifier": APP},
    "200": {"KuroGameIdentifier": "com.other.app"},
    "300": {"KuroGameIdentifier": APP},
    "500": {"KuroGameIdentifier": APP},
}
VERSIONS = {
    "100": {"version": "4.9.0", "key": "keyA"},
    "200": {"version": "4.9.1", "key": "keyB"},
    "300": {"version": "4.9.0", "key": ""},
    "400": {"version": "4.9.0", "key": "keyA"},
    "500": {"version": "4.8.0", "key": ""},
}


class ResolveRootsTest(unittest.TestCase):
    def setUp(self):
        self.roots = resolve_roots(VERSIONS, CLIENTS, "standalone", "Release")

    def test_builds_a_root_from_both_tables(self):
        self.assertEqual(
            "client/patch/keyB/com.other.app/4.9.1/standalone/Release", self.roots[200]
        )

    def test_borrows_the_key_of_a_revision_with_the_same_version(self):
        self.assertEqual(
            f"client/patch/keyA/{APP}/4.9.0/standalone/Release", self.roots[300]
        )

    def test_leaves_out_a_revision_missing_from_either_table(self):
        self.assertNotIn(400, self.roots)

    def test_leaves_out_a_revision_without_any_key(self):
        self.assertNotIn(500, self.roots)


def make_info(sha1: str, in_pkg: int = 0) -> FileInfo:
    return FileInfo("", sha1, 1, 1, in_pkg)


class LocateInstallTest(unittest.TestCase):
    def test_follows_the_package_copy_only_when_it_matches(self):
        index = Index(
            "",
            {
                "same": make_info("a"),
                "changed": make_info("b"),
                "left_out": make_info("c"),
                "missing_inner": make_info("d"),
                "nowhere": make_info("e"),
            },
        )
        package = Index(
            "",
            {
                "same": make_info("a"),
                "changed": make_info("old"),
                "left_out": make_info("c", in_pkg=1),
                "missing_inner": make_info("d"),
                "nowhere": make_info("e"),
            },
        )
        resource = {"same", "changed", "left_out"}
        document = {"changed", "left_out", "missing_inner"}

        located = locate_install(index, package, resource, document)

        self.assertEqual(
            {
                "same": "resource/matrix/same",
                "changed": "document/matrix/changed",
                "left_out": "document/matrix/left_out",
                "missing_inner": "document/matrix/missing_inner",
            },
            located,
        )

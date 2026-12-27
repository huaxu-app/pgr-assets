import unittest

from pgr_assets.game.errors import SourceIndexError
from pgr_assets.game.matrix import (
    MANIFEST_FILE,
    MANIFEST_NAME,
    Manifest,
    hash_name,
    recover_names,
    unwrap_bundle,
)


def make_file_name(name: str) -> str:
    return hash_name(name) + ".uab"


class HashNameTest(unittest.TestCase):
    def test_manifest_file_is_the_hash_of_its_name(self):
        self.assertEqual("37ec7ceb97560217", hash_name(MANIFEST_NAME))
        self.assertEqual("37ec7ceb97560217", MANIFEST_FILE)


class UnwrapBundleTest(unittest.TestCase):
    def test_strips_the_header(self):
        header = b"HARUINKUROGAME".ljust(32, b"\0")
        self.assertEqual(b"UnityFS\0rest", unwrap_bundle(header + b"UnityFS\0rest"))

    def test_leaves_a_bare_bundle_alone(self):
        self.assertEqual(b"UnityFS\0rest", unwrap_bundle(b"UnityFS\0rest"))


class RecoverNamesTest(unittest.TestCase):
    manifest = Manifest(
        files=[],
        assets=["Assets/Product/UI/Foo/Bar.prefab", "Assets/Product/UI/Foo/Baz.png"],
        owners=[],
    )

    def test_recovers_every_route(self):
        files = {
            make_file_name("assets/product/ui/foo/bar.prefab.ab"): "asset",
            make_file_name("assets/product/ui/foo.ab"): "folder",
            make_file_name("xtreecalcnew_texture_000042.ab"): "shared",
            make_file_name("assets/product/ui/gone/single.png.ab"): "known",
            make_file_name("__boundary_x"): "read",
        }

        names = dict(
            recover_names(
                files,
                self.manifest,
                lambda file: "__boundary_x",
                ["assets/product/ui/gone/single.png.ab", "assets/unrelated.ab"],
            )
        )

        self.assertEqual(
            {
                "assets/product/ui/foo/bar.prefab.ab",
                "assets/product/ui/foo.ab",
                "xtreecalcnew_texture_000042.ab",
                "assets/product/ui/gone/single.png.ab",
                "__boundary_x",
            },
            set(names.values()),
        )
        self.assertEqual(set(files), set(names))

    def test_rejects_a_name_that_does_not_hash_to_its_file(self):
        files = [make_file_name("__boundary_x")]
        with self.assertRaises(SourceIndexError):
            list(recover_names(files, self.manifest, lambda file: "__boundary_y"))

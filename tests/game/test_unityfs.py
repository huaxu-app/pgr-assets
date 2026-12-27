import os
import unittest
from unittest import mock

import lz4.block

import pgr_assets.game  # noqa: F401  sets the decrypt key
from pgr_assets.game import net, unityfs
from pgr_assets.game.errors import BlobDownloadError
from pgr_assets.game.matrix import hash_name, read_bundle_name

KURO_HEADER = 32
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
BUNDLES = {
    "bundle_plain.uab": "assets/product/effect/texture/cunse700.png.ab",
    "bundle_encrypted.uab": "assets/temp/bytes/share/fight/npc/npcanimationevent.ab",
    "bundle_later_block.uab": "xtreecalcnew_controller_000626.ab",
}


def read_fixture(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), "rb") as handle:
        return handle.read()


class ReadNameTest(unittest.TestCase):
    def read(self, data: bytes) -> tuple[str, list[tuple[int, int]]]:
        requests = []

        def read_range(start: int, end: int) -> bytes:
            requests.append((start, end))
            return data[start:end]

        return unityfs.read_name(read_range, len(data)), requests

    def test_reads_every_fixture(self):
        for fixture, expected in BUNDLES.items():
            name, _ = self.read(read_fixture(fixture))
            self.assertEqual(expected, name, fixture)

    def test_reads_a_small_bundle_in_one_request(self):
        _, requests = self.read(read_fixture("bundle_plain.uab"))
        self.assertEqual(1, len(requests))

    def test_follows_the_name_into_a_later_block(self):
        _, requests = self.read(read_fixture("bundle_later_block.uab"))
        self.assertGreater(len(requests), 1)

    def test_reads_on_from_any_first_range(self):
        for fixture, expected in BUNDLES.items():
            data = read_fixture(fixture)
            for size in range(KURO_HEADER + 64, len(data), max(1, len(data) // 1500)):
                with mock.patch.object(unityfs, "_FIRST_READ", size):
                    name, _ = self.read(data)

                self.assertEqual(expected, name, (fixture, size))

    def test_rejects_what_is_not_unityfs(self):
        with self.assertRaises(unityfs.Unreadable):
            unityfs.read_name(lambda start, end: bytes(end - start), 200)

    def test_gives_up_when_ranges_are_not_supported(self):
        with self.assertRaises(unityfs.Unreadable):
            unityfs.read_name(lambda start, end: None, 200)


class ReadBundleNameTest(unittest.TestCase):
    def test_reads_the_whole_bundle_when_ranges_are_not_supported(self):
        data = read_fixture("bundle_encrypted.uab")
        expected = BUNDLES["bundle_encrypted.uab"]
        name = read_bundle_name(
            f"{hash_name(expected)}.uab",
            lambda start, end: None,
            lambda: data,
            len(data),
        )
        self.assertEqual(expected, name)

    def test_reads_the_whole_bundle_when_the_ranges_give_a_wrong_name(self):
        data = read_fixture("bundle_encrypted.uab")
        other = read_fixture("bundle_plain.uab")
        expected = BUNDLES["bundle_encrypted.uab"]
        name = read_bundle_name(
            f"{hash_name(expected)}.uab",
            lambda start, end: other[start:end],
            lambda: data,
            len(other),
        )
        self.assertEqual(expected, name)

    def test_reads_the_whole_bundle_when_a_range_fails(self):
        def fail(start: int, end: int) -> bytes:
            raise BlobDownloadError("416")

        data = read_fixture("bundle_encrypted.uab")
        expected = BUNDLES["bundle_encrypted.uab"]
        name = read_bundle_name(
            f"{hash_name(expected)}.uab", fail, lambda: data, len(data)
        )
        self.assertEqual(expected, name)

    def test_fails_when_unitypy_cannot_read_it_either(self):
        data = b"UnityXX\0" + bytes(64)
        with self.assertRaises(Exception):  # noqa: B017, whatever UnityPy raises must stop the run
            read_bundle_name(
                "file.uab", lambda start, end: data[start:end], lambda: data, len(data)
            )


class DecodePrefixTest(unittest.TestCase):
    data = b"".join(
        f"assets/product/{i % 37}/name{i}.ab\n".encode() for i in range(2000)
    )
    block = lz4.block.compress(data, store_size=False)

    def test_decodes_a_whole_block(self):
        self.assertEqual(self.data, unityfs._decode_prefix(self.block, len(self.data)))

    def test_decodes_a_truncated_block_as_far_as_it_goes(self):
        for cut in (1, 100, 1000, len(self.block) // 2):
            out = unityfs._decode_prefix(self.block[:cut], len(self.data))
            self.assertEqual(self.data[: len(out)], out, cut)

    def test_decodes_an_overlapping_match(self):
        data = b"a" * 1000 + b"bc" * 500
        block = lz4.block.compress(data, store_size=False)
        self.assertEqual(data, unityfs._decode_prefix(block, len(data)))


class FakeResponse:
    def __init__(self, status: int, content_range: str = ""):
        self.status_code = status
        self.headers = {"Content-Range": content_range}
        self.content = b"data"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FetchRangeTest(unittest.TestCase):
    def fetch(self, response: FakeResponse):
        session = mock.Mock()
        session.get.return_value = response
        with mock.patch.object(net, "get_session", return_value=session):
            return net.fetch_range("http://host/file", 10, 20)

    def test_returns_the_range(self):
        self.assertEqual(b"data", self.fetch(FakeResponse(206, "bytes 10-19/100")))

    def test_returns_none_when_the_range_is_ignored(self):
        self.assertIsNone(self.fetch(FakeResponse(200)))

    def test_rejects_a_different_range(self):
        with self.assertRaises(BlobDownloadError):
            self.fetch(FakeResponse(206, "bytes 0-9/100"))

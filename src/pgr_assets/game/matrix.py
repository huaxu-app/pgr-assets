import hashlib
import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from itertools import chain
from typing import Any, NamedTuple

import msgpack
import UnityPy
from tqdm import tqdm
from UnityPy.enums import ClassIDType

from pgr_assets.tables import read_textasset_bytes

from . import unityfs
from .errors import SourceIndexError
from .net import MAX_IN_FLIGHT

logger = logging.getLogger("pgr-assets.game")

_BUNDLE_MAGIC = b"HARUINKUROGAME"
_BUNDLE_HEADER_SIZE = 32
_BUNDLE_SUFFIX = ".uab"

_INDEX_CONTAINERS = ("index.bytes", "inpkgindex.bytes")
_INDEX_FIELDS = 6

MANIFEST_NAME = "matrixmanifest"
_MANIFEST_CONTAINER = f"{MANIFEST_NAME}.bytes"

_SHARED_KINDS = ("prefab", "mat", "texture", "other", "asset", "anim", "controller")
_SHARED_LIMIT = 50_000
_FASHION_IDS = range(6_000_000, 7_000_000)

# a whole bundle can be 72 MB, and about 2.8x that once UnityPy parses it
_WHOLE_READS = threading.BoundedSemaphore(16)


def hash_name(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()[:16]


MANIFEST_FILE = hash_name(MANIFEST_NAME)


class FileInfo(NamedTuple):
    path: str
    sha1: str
    size: int
    revision: int
    in_pkg: int


@dataclass(frozen=True)
class Index:
    sha1: str
    files: dict[str, FileInfo]


@dataclass(frozen=True)
class Manifest:
    files: list[str]
    assets: list[str]
    owners: list[int]


def unwrap_bundle(data: bytes) -> bytes:
    """
    Removes KURO header from bundle (or passes straight through if absent)
    """
    if data.startswith(_BUNDLE_MAGIC):
        return data[_BUNDLE_HEADER_SIZE:]

    return data


def open_bundle(data: bytes) -> UnityPy.Environment:
    return UnityPy.Environment(unwrap_bundle(data), path="")


def read_index(data: bytes) -> Index:
    files = {}
    for file, entry in _read_msgpack(data, _INDEX_CONTAINERS)[0].items():
        if len(entry) != _INDEX_FIELDS:
            raise SourceIndexError(
                f"{file} has {len(entry)} fields, expected ${_INDEX_FIELDS}"
            )

        path, sha1, size, revision, _, in_pkg = entry
        files[file] = FileInfo(path, sha1, size, revision, in_pkg)

    return Index(hashlib.sha1(data).hexdigest(), files)


def read_manifest(data: bytes) -> Manifest:
    slots = _read_msgpack(data, (_MANIFEST_CONTAINER,))
    return Manifest(slots[0], slots[1], [owner[0] for owner in slots[4]])


def read_bundle_name(
    file: str,
    read_range: Callable[[int, int], bytes | None],
    read_whole: Callable[[], bytes],
    size: int,
) -> str:
    try:
        name = unityfs.read_name(read_range, size)
        if _is_name_of(name, file):
            return name

        _warn_whole("m_Name does not hash to its file")
    except unityfs.Unreadable as error:
        _warn_whole(str(error))
    except Exception as error:  # noqa: BLE001  the whole read decides
        _warn_whole(type(error).__name__)

    with _WHOLE_READS:
        env = open_bundle(read_whole())
        bundle = next(o for o in env.objects if o.type == ClassIDType.AssetBundle)
        return bundle.read().m_AssetBundleName


# once per reason
@cache
def _warn_whole(reason: str) -> None:
    logger.warning(f"Reading whole bundles for their names: {reason}")


def recover_names(
    files: Iterable[str],
    manifest: Manifest,
    read_name: Callable[[str], str],
    known: Iterable[str] = (),
) -> Iterator[tuple[str, str]]:
    """
    Reverse the hashed names of the bundles, yielding each file with its name. This happens in two stages:
    1. Generate a large amount of candidates, this satisfies the patterns for generic images bundles and such,
       plus known names
    2. Read the remaining names directly from the bundles

    We prefer 1 since 2 requires us to download the bundle to determine whats in it.
    """
    wanted = {file.removesuffix(_BUNDLE_SUFFIX): file for file in files}

    guesses = chain(
        [MANIFEST_NAME],
        _guess_asset_names(manifest.assets),
        _guess_generated_names(),
        known,
    )
    for candidate in guesses:
        if not wanted:
            return

        file = wanted.pop(hash_name(candidate), None)
        if file is not None:
            yield file, candidate

    if not wanted:
        return

    def read(file: str) -> tuple[str, str]:
        name = read_name(file)
        if not _is_name_of(name, file):
            # sanity check against kuro bs
            raise SourceIndexError(
                f"Name mismatch: {file} holds bundle {name} (which hashes to {hash_name(name)} instead)"
            )

        return file, name

    with ThreadPoolExecutor(MAX_IN_FLIGHT) as pool:
        yield from tqdm(
            pool.map(read, wanted.values()),
            total=len(wanted),
            desc="Recovering names",
            unit="bundle",
        )


def _is_name_of(name: str, file: str) -> bool:
    return hash_name(name) == file.removesuffix(_BUNDLE_SUFFIX)


def _read_msgpack(data: bytes, containers: tuple[str, ...]) -> Any:
    env = open_bundle(data)
    # folders change between builds, but file names stay the same
    path = next((p for p in env.container if p.split("/")[-1] in containers), None)
    if path is None:
        raise SourceIndexError(f"No {' or '.join(containers)} in the bundle")

    return msgpack.loads(read_textasset_bytes(env, path), strict_map_key=False)


def _guess_asset_names(paths: Iterable[str]) -> Iterator[str]:
    # A bundle is named after an asset it holds or a folder above it
    seen: set[str] = set()
    for path in paths:
        name = path.lower()
        while name and name not in seen:
            seen.add(name)
            yield f"{name}.ab"
            name = name.rpartition("/")[0]


def _guess_generated_names() -> Iterator[str]:
    for kind in _SHARED_KINDS:
        for number in range(_SHARED_LIMIT):
            yield f"xtreecalcnew_{kind}_{number:06d}.ab"

    for fashion in _FASHION_IDS:
        yield f"xfashion_{fashion}.ab"

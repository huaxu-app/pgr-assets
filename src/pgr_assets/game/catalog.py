import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import NamedTuple

import msgpack

from pgr_assets.disk import write_bytes

from .errors import SourceIndexError
from .matrix import (
    MANIFEST_FILE,
    Index,
    read_bundle_name,
    read_manifest,
    recover_names,
)

logger = logging.getLogger("pgr-assets.game")


class Entry(NamedTuple):
    file: str
    sha1: str
    size: int


@dataclass(frozen=True)
class Catalog:
    entries: dict[str, Entry]
    owners: dict[str, str]

    def find_owner(self, asset: str) -> str | None:
        return self.owners.get(asset.lower())

    def find_owners(self, prefix: str, suffix: str = "") -> set[str]:
        return {
            name
            for asset, name in self.owners.items()
            if asset.startswith(prefix) and asset.endswith(suffix)
        }


def build_catalog(
    index: Index, fetch: Callable[[str], bytes], known: Iterable[str] = ()
) -> Catalog:
    if MANIFEST_FILE not in index.files:
        raise SourceIndexError("The origin does not hold the manifest of its index")

    manifest = read_manifest(fetch(MANIFEST_FILE))
    names = {file: info.path for file, info in index.files.items() if info.path}
    nameless = [file for file in index.files if file not in names]
    names |= recover_names(
        nameless, manifest, lambda file: read_bundle_name(fetch(file)), known
    )

    entries = {
        names[file]: Entry(file, info.sha1, info.size)
        for file, info in index.files.items()
    }
    owners = {
        asset.lower(): names[manifest.files[owner]]
        for asset, owner in zip(manifest.assets, manifest.owners)
        if manifest.files[owner] in names
    }
    # 7.0 manifests leave out the bundles named after their single asset
    for name in entries:
        if name.endswith(".ab"):
            owners.setdefault(name.removesuffix(".ab"), name)

    return Catalog(entries, owners)


def read_catalog(path: str, stamp: str) -> Catalog | None:
    try:
        with open(path, "rb") as handle:
            data = msgpack.loads(handle.read(), strict_map_key=False)
    except (OSError, ValueError):
        return None

    if not isinstance(data, dict) or data.get("stamp") != stamp:
        return None

    entries = {name: Entry(*entry) for name, entry in data["entries"].items()}
    # Share each name between entries and owners as a fresh build does, saving memory
    names = {name: name for name in entries}
    owners = {asset: names.get(name, name) for asset, name in data["owners"].items()}
    return Catalog(entries, owners)


def read_known_names(paths: Iterable[str]) -> set[str]:
    """
    Bundle names of other cached catalogs, most of which carry over between builds
    """
    names: set[str] = set()
    for path in paths:
        try:
            with open(path, "rb") as handle:
                data = msgpack.loads(handle.read(), strict_map_key=False)
        except (OSError, ValueError):
            continue

        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            names.update(data["entries"])

    return names


def write_catalog(path: str, stamp: str, catalog: Catalog) -> None:
    data = {"stamp": stamp, "entries": catalog.entries, "owners": catalog.owners}
    try:
        write_bytes(path, msgpack.dumps(data) or b"")
    except OSError as error:
        logger.warning(f"Could not cache the catalog: {error!r}")

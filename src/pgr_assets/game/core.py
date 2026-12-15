import glob
import hashlib
import os

import UnityPy

from .catalog import (
    Catalog,
    build_catalog,
    read_catalog,
    read_known_names,
    write_catalog,
)
from .errors import BlobDownloadError, BlobNotFoundException
from .matrix import open_bundle
from .origins import (
    PATCHES,
    REGIONS,
    Channel,
    Origin,
    open_install,
    open_obb,
    open_patch,
    read_launcher,
)


class Game:
    def __init__(
        self,
        region: str | None,
        version: tuple[int, int, int],
        catalog: Catalog,
        origin: Origin,
    ):
        self.region = region
        self.version = version
        self.catalog = catalog
        self._locations = origin.locations
        self._read = origin.read

    def fetch(self, name: str) -> bytes:
        entry = self.catalog.entries.get(name)
        if entry is None:
            raise BlobNotFoundException(f"{name} is not in this build")

        data = self._read(self._locations[entry.file])
        if hashlib.sha1(data).hexdigest() != entry.sha1:
            raise BlobDownloadError(f"{name} does not match its sha1")

        return data

    def load(self, name: str) -> UnityPy.Environment:
        return open_bundle(self.fetch(name))


def open_game(
    region: str | None,
    cache_dir: str,
    *,
    channel: Channel = Channel.DEFAULT,
    patch: str | None = None,
    install: str | None = None,
    obb: str | None = None,
    version: str | None = None,
) -> Game:
    """
    Defaults to global, except for local installation which will get None
    """
    if install and obb:
        raise ValueError("Cannot combine install & obb")
    if patch and (install or obb):
        raise ValueError("Patch override only works on CDN runs")
    if (version is None) != (obb is None):
        raise ValueError("Version only relevant to obb")

    if obb is not None and version is not None:
        origin, game_version = open_obb(obb), _parse_version(version)
    elif install is not None:
        origin, config = open_install(install)
        if region and config.bundle_id != PATCHES[REGIONS[region].patch].app_id:
            raise ValueError(f"{install} is a {config.bundle_id} client, not {region}")

        game_version = _parse_version(config.display_version)
    else:
        region = region or "global"
        launcher_version, config = read_launcher(region, channel, cache_dir)
        game_version = _parse_version(launcher_version)
        origin = open_patch(patch or REGIONS[region].patch, config, game_version)

    return Game(region, game_version, _load_catalog(origin, cache_dir), origin)


def _load_catalog(origin: Origin, cache_dir: str) -> Catalog:
    path = os.path.join(cache_dir, ".meta", f"catalog-{origin.label}")
    stamp = f"{origin.index.sha1}-{len(origin.locations)}"
    catalog = read_catalog(path, stamp)
    if catalog is None:
        others = glob.glob(os.path.join(cache_dir, ".meta", "catalog-*"))
        catalog = build_catalog(origin.index, origin.fetch, read_known_names(others))
        write_catalog(path, stamp, catalog)

    return catalog


def _parse_version(version: str) -> tuple[int, int, int]:
    major, minor, patch = (int(part) for part in version.split(".")[:3])
    return major, minor, patch

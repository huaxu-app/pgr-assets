import io
import logging
import os
import re
from contextlib import suppress
from typing import BinaryIO

from pgr_assets.disk import write_bytes
from pgr_assets.game import BlobNotFoundException, Game, unwrap_bundle

logger = logging.getLogger("pgr-assets")

SHA1_LEN = 40
SHA1_HEX = re.compile(rf"[0-9a-f]{{{SHA1_LEN}}}")


def _evict_stale(path: str) -> None:
    """
    Drop stale copies of a bundle.
    """
    directory, current = os.path.split(path)
    stem = current[: -(SHA1_LEN + 1)]
    for entry in os.scandir(directory):
        if entry.name == current or not entry.name.startswith(f"{stem}."):
            continue
        if SHA1_HEX.fullmatch(entry.name[len(stem) + 1 :]):
            logger.debug(f"Evicting stale cache entry {entry.name}")
            # A prefetch thread can land the same bundle at the same moment
            with suppress(FileNotFoundError):
                os.remove(entry.path)


def _write(path: str, data: bytes) -> None:
    write_bytes(path, data)
    _evict_stale(path)


class BundleStore:
    """
    Content-addressed disk cache of bundle bytes.

    The catalog sha1 is the hash of what `Game.fetch` returns, so it names the
    cache entry directly and a patched bundle lands on a new path instead of
    invalidating an old one. The old copies get swept up after
    """

    def __init__(self, game: Game, cache_dir: str):
        self.game = game
        self.cache_dir = cache_dir

    def _entry(self, bundle: str) -> str | None:
        """
        Cache path of the bundle, None when the catalog does not list it
        """
        entry = self.game.catalog.entries.get(bundle)
        if entry is None:
            return None
        return os.path.join(self.cache_dir, f"{bundle}.{entry.sha1}")

    def size(self, bundle: str) -> int:
        """
        On-disk size of the cached entry, 0 when it is not cached yet.
        """
        path = self._entry(bundle)
        if path is None:
            return 0
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def ensure(self, bundle: str) -> None:
        """
        Fetch a bundle into the cache without reading it back.
        """
        path = self._entry(bundle)
        if path is not None and not os.path.exists(path):
            _write(path, self.game.fetch(bundle))

    def open(self, bundle: str) -> BinaryIO:
        path = self._entry(bundle)
        if path is None:
            raise BlobNotFoundException(f"{bundle} is not in this build")

        self.ensure(bundle)
        with open(path, "rb") as f:
            return io.BytesIO(unwrap_bundle(f.read()))

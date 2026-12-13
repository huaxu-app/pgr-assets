import UnityPy

from .catalog import Catalog, Entry
from .core import Game, open_game
from .errors import (
    BlobDownloadError,
    BlobNotFoundException,
    SourceError,
    SourceIndexError,
)
from .matrix import unwrap_bundle
from .origins import Channel

DECRYPT_KEY = "XxecodrPeGaka2e6"
UnityPy.set_assetbundle_decrypt_key(DECRYPT_KEY)

__all__ = [
    "BlobDownloadError",
    "BlobNotFoundException",
    "Catalog",
    "Channel",
    "Entry",
    "Game",
    "SourceError",
    "SourceIndexError",
    "open_game",
    "unwrap_bundle",
]

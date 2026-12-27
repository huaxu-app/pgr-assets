import argparse
import os
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from typing import Literal

from platformdirs import user_cache_dir
from tap import Tap

from pgr_assets.asset_paths import TEMP_BUNDLE_MARKER, TEXTURE_BUNDLE_MARKER
from pgr_assets.game import Catalog, Channel, Game, open_game
from pgr_assets.lazyenv import LazyEnv
from pgr_assets.store import BundleStore


class BaseArgs(Tap):
    preset: Literal["global", "korea", "japan", "taiwan", "china"] | None = (
        None  # Preset to use for downloading assets
    )
    prerelease: bool = False  # Use the launcher's predownload channel
    patch: (
        Literal[
            "EN_PC", "EN", "KR_PC", "KR", "JP_PC", "JP", "TW_PC", "TW", "CN_PC", "CN"
        ]
        | None
    ) = None
    game_dir: str | None = None  # Path to an installed game directory
    obb: str | None = None  # Read an Android asset pack, needs --version
    version: str | None = None  # The version of an --obb
    cache_dir: str = ".env"  # Directory for downloaded bundles

    def configure(self) -> None:
        # Accept --log-level after the subcommand too; SUPPRESS stops the subparser
        # default from clobbering a value given before the subcommand.
        self.add_argument(
            "--log-level",
            default=argparse.SUPPRESS,
            help="Set log verbosity (e.g. debug, info, warning)",
        )


class BundleCommandArgs(BaseArgs):
    """Shared flags and selection logic for commands that operate on a chosen
    set of bundles and write them to an output directory (``extract``/``bundles``)."""

    output: str  # Output directory to use.

    all_temp: bool = False  # Extract all temp (text) bundles
    all_audio: bool = False  # Extract all audio bundles
    all_video: bool = False  # Extract all video bundles
    all_images: bool = False  # Extract all image bundles
    all: bool = False  # Extract all I can find

    bundles: list[str]  # Bundles to extract

    def configure(self) -> None:
        super().configure()
        self.add_argument("bundles", nargs="*", help="Bundles to extract")


def selected_bundles(args: BundleCommandArgs, catalog: Catalog) -> set[str]:
    """
    The named bundles, the owners of named asset paths, and everything the
    --all* flags match
    """
    listed = set()
    for target in args.bundles:
        if target in catalog.entries:
            listed.add(target)
            continue

        owners = catalog.find_owners(target.lower())
        if not owners:
            raise ValueError(f"{target} names no bundle or asset")

        listed |= owners

    temp = catalog.find_owners(TEMP_BUNDLE_MARKER) if args.all_temp else set()
    images = catalog.find_owners(TEXTURE_BUNDLE_MARKER) if args.all_images else set()
    listed.update(
        name
        for name in catalog.entries
        if args.all
        or (name.endswith(".ab") and (name in temp or name in images))
        or (args.all_audio and name.endswith(".acb"))
        or (args.all_video and name.endswith(".usm"))
    )
    return listed


HIGHLIGHT = "\033[01;31m"  # bold red, matching grep's default
RESET = "\033[0m"


def filter_bundles(bundles: Iterable[str], patterns: Sequence[str]) -> list[str]:
    """Sort bundles; with patterns, keep those matching every one as a
    case-insensitive substring of the full path (AND-combined)."""
    ordered = sorted(bundles)
    if not patterns:
        return ordered
    needles = [p.lower() for p in patterns]
    return [b for b in ordered if all(n in b.lower() for n in needles)]


def highlight(text: str, patterns: Sequence[str]) -> str:
    """Wrap every case-insensitive match of any pattern in ANSI color, grep-style.
    Overlapping matches are merged so codes never nest."""
    lowered = text.lower()
    spans: list[tuple[int, int]] = []
    for p in patterns:
        needle = p.lower()
        start = lowered.find(needle) if needle else -1
        while start >= 0:
            spans.append((start, start + len(needle)))
            start = lowered.find(needle, start + len(needle))
    if not spans:
        return text

    spans.sort()
    merged = [spans[0]]
    for s, e in spans[1:]:
        if s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    out: list[str] = []
    prev = 0
    for s, e in merged:
        out.append(text[prev:s])
        out.append(HIGHLIGHT + text[s:e] + RESET)
        prev = e
    out.append(text[prev:])
    return "".join(out)


def resolve_home() -> str:
    return os.environ.get("PGR_ASSETS_HOME") or user_cache_dir(
        "pgr-assets", appauthor=False
    )


def open_game_from_args(args: BaseArgs) -> Game:
    return open_game(
        args.preset,
        resolve_home(),
        channel=Channel.PREDOWNLOAD if args.prerelease else Channel.DEFAULT,
        patch=args.patch,
        install=args.game_dir,
        obb=args.obb,
        version=args.version,
    )


@contextmanager
def open_lazy_env(args: BaseArgs) -> Iterator[LazyEnv]:
    """
    Open the game and a LazyEnv over every bundle it lists, cached under `--cache-dir`
    """
    game = open_game_from_args(args)
    catalog = {name.lower() for name in game.catalog.entries}
    env = LazyEnv(BundleStore(game, args.cache_dir), catalog, resolve_home())
    try:
        yield env
    finally:
        env.close()

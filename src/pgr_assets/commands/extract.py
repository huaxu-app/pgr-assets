import concurrent.futures
import ctypes
import dbm.sqlite3
import gc
import hashlib
import json
import logging
import os
import signal
import sqlite3
import sys
from collections.abc import MutableMapping
from contextlib import nullcontext
from multiprocessing.queues import Queue
from typing import Optional

from tqdm import tqdm

from pgr_assets import extractors
from pgr_assets.audio import ACB, CueRegistry
from pgr_assets.audio.paths import AUDIO_DIR, sheet_base_name
from pgr_assets.audio.render import MP3, WAV, AudioFormat
from pgr_assets.audio.variants import (
    collect_variants,
    write_aggregate,
    write_bank_variants,
)
from pgr_assets.disk import write_bytes
from pgr_assets.game import BlobNotFoundException, Game, SourceError
from pgr_assets.image_names import (
    bundle_naming_keys,
    find_ambiguous_images,
    make_image_reference,
)
from pgr_assets.logging_setup import log_to_queue, worker_logs

from ..extractors.video_encoders import BaseVideoEncoder, HlsEncoder, WebMp4Encoder
from .helpers import BundleCommandArgs, open_game_from_args, selected_bundles

logger = logging.getLogger("pgr-assets")

AUDIO_KEY = 62855594017927612

PR_SET_PDEATHSIG = 1

# Memory follows bundle size, so bundles from this size on run first, on fewer
# workers that each encode on several threads
HEAVY_BUNDLE_SIZE = 10 * 2**20
ENCODE_THREADS = 4

# What process() converts; the manifest and patch bytes own asset paths too
_HANDLED = (".ab", ".acb", ".awb", ".usm")

# Worker-local handle to the shared State.
_WORKER_STATE: Optional["State"] = None


class ExtractCommand(BundleCommandArgs):
    convert_binary_tables: bool = False  # Convert supported binary tables to CSV
    raw_audio: bool = False  # Write WAV audio instead of MP3
    hls: bool = False  # Write HLS variants alongside MP4 videos
    no_webp: bool = False  # Skip WebP images and thumbnails, write PNG only

    skip_db: str | None = None  # Skip cache, one sha1 per extracted bundle
    cache: str | None = None  # Deprecated, use --skip-db
    write_settings: bool = (
        False  # Write preset, version and asset metadata to settings.json
    )

    workers: int = 0  # Non-video workers (0 = twice CPU count)
    fail_on_error: bool = False  # Exit with a non-zero status if any bundle fails

    def configure(self) -> None:
        super().configure()
        self.set_defaults(func=extract_cmd)


class State:
    output_dir: str
    game: Game
    cues: CueRegistry
    convert_binary_tables: bool
    webp: bool
    audio_format: AudioFormat
    video_encoders: list[BaseVideoEncoder]
    ambiguous_images: dict[str, str]
    naming_keys: dict[str, str]

    def __init__(self, game: Game, args: ExtractCommand):
        self.game = game
        self.cues = CueRegistry()
        self.output_dir = args.output
        self.convert_binary_tables = args.convert_binary_tables
        self.webp = not args.no_webp
        self.audio_format = WAV if args.raw_audio else MP3
        self.ambiguous_images = {}
        self.naming_keys = {}

        self.video_encoders = [WebMp4Encoder()]
        if args.hls:
            self.video_encoders.append(HlsEncoder())

    def cache_value(self, bundle: str) -> bytes:
        # an image's output name depends on its rivals, so a rival coming or going is a change
        value = self.game.catalog.entries[bundle].sha1
        naming = self.naming_keys.get(bundle)
        if naming:
            value += "+" + hashlib.sha1(naming.encode()).hexdigest()
        return value.encode()

    def load_cues(self):
        self.cues.init(self.game)


def is_heavy(bundle: str, state: State) -> bool:
    size = state.game.catalog.entries[bundle].size
    return bundle.endswith(".ab") and size >= HEAVY_BUNDLE_SIZE


def process_bundle(bundle: str, state: State):
    env = state.game.load(bundle)
    logger.debug(f"Extracting {bundle}")
    extractors.extract_bundle(
        env,
        output_dir=state.output_dir,
        game_version=state.game.version[:2],
        allow_binary_table_convert=state.convert_binary_tables,
        ambiguous_images=state.ambiguous_images,
        webp=state.webp,
        encode_threads=ENCODE_THREADS if is_heavy(bundle, state) else 1,
    )


def process_audio(bundle: str, state: State):
    cue_sheet = state.cues.get_cue_sheet(bundle)

    awb_data = b""

    if cue_sheet is not None:
        acb_file = cue_sheet.acb
        base_name = cue_sheet.base_name
        acb_data = state.game.fetch(cue_sheet.acb)
        if cue_sheet.awb:
            awb_data = state.game.fetch(cue_sheet.awb)
    else:
        acb_file = bundle
        base_name = sheet_base_name(bundle)
        acb_data = state.game.fetch(bundle)
        try:
            awb_data = state.game.fetch(bundle.replace(".acb", ".awb"))
        except SourceError:
            # AWB is optional (the ACB may carry its waveforms inline) and its
            # absence or an unreachable CDN shouldn't fail the ACB.
            pass

    acb = ACB(acb_data, awb_data)
    logger.debug(f"Extracting {acb_file}")
    dirname = os.path.join(state.output_dir, AUDIO_DIR, base_name)
    variants = acb.extract(AUDIO_KEY, dirname, state.audio_format)
    write_bank_variants(dirname, variants)


def process_usm(bundle: str, state: State):
    if len(state.video_encoders) == 0:
        raise RuntimeError("No video encoders specified, cannot encode videos")

    filename = bundle.split("/", 2)[2].split(".")[0].lower()
    data = state.game.fetch(bundle)
    usm = extractors.PGRUSM(data, key=AUDIO_KEY)
    logger.debug(f"Extracting {filename}")
    usm.extract_video(
        os.path.join(state.output_dir, "video", filename), state.video_encoders
    )


def _die_with_parent(parent: int):
    """
    A killed parent leaves pool workers blocked on their queue for good, holding
    on to all of their memory
    """
    if sys.platform != "linux":
        return
    ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
    # The parent may already be gone by the time the signal is armed
    if os.getppid() != parent:
        os._exit(1)


def _init_worker(state: State, queue: Queue, level: int, parent: int):
    _die_with_parent(parent)
    log_to_queue(queue, level)
    global _WORKER_STATE
    _WORKER_STATE = state


def process(bundle: str) -> bool:
    state = _WORKER_STATE
    assert state is not None
    try:
        if bundle.endswith(".ab"):
            process_bundle(bundle, state)
            # UnityPy environments are cycles, and the collector counts objects
            # rather than bytes, so a dead bundle would otherwise linger
            gc.collect()
        elif bundle.endswith(".acb"):
            process_audio(bundle, state)
        elif bundle.endswith(".awb"):
            pass  # ignore awb files, they're extracted with the acb
        elif bundle.endswith(".usm"):
            process_usm(bundle, state)
        else:
            raise ValueError(f"Unsupported bundle type: {bundle}")

        return True
    except BlobNotFoundException as e:
        logger.error(f"Could not resolve {bundle}: {e}")
        return False
    except Exception as e:
        logger.exception(f"Failed to process {bundle}", exc_info=e)
        return False


def execute_in_pool(
    bundles: list[str],
    state: State,
    cache: MutableMapping[bytes, bytes] | None,
    use_processes: bool,
    max_workers: int | None = None,
) -> int:
    fail_count = 0

    with worker_logs() as (queue, level):
        if use_processes:
            # Worker processes receive the (already warmed) state once via the
            # initializer, so only the bundle name is sent per task.
            executor = concurrent.futures.ProcessPoolExecutor(
                max_workers=max_workers,
                initializer=_init_worker,
                initargs=(state, queue, level, os.getpid()),
            )
        else:
            # Threads use this process's shared worker state.
            global _WORKER_STATE
            _WORKER_STATE = state
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)

        with executor:
            future_to_bundle = {
                executor.submit(process, bundle): bundle for bundle in bundles
            }
            for future in tqdm(
                concurrent.futures.as_completed(future_to_bundle),
                total=len(future_to_bundle),
            ):
                bundle = future_to_bundle[future]
                try:
                    ok = future.result()
                except Exception as e:
                    # Record worker crashes as failed bundles.
                    logger.exception(f"Worker crashed on {bundle}", exc_info=e)
                    ok = False

                if not ok:
                    fail_count += 1
                    continue

                if cache is not None:
                    cache[bundle.encode()] = state.cache_value(bundle)

    return fail_count


def report_results(ok_count: int, fail_count: int):
    if fail_count:
        logger.error(
            f"Extracted {ok_count} bundles, {fail_count} failed (see errors above)"
        )
    else:
        logger.info(f"Extracted {ok_count} bundles, 0 failed")


def extract_cmd(args: ExtractCommand):
    game = open_game_from_args(args)
    state = State(game, args)
    state.ambiguous_images = find_ambiguous_images(game.catalog.owners)
    state.naming_keys = bundle_naming_keys(game.catalog.owners, state.ambiguous_images)

    listed_bundles = selected_bundles(args, game.catalog)

    if len(listed_bundles) == 0:
        logger.error("No bundles specified")
        sys.exit(1)

    unhandled = {b for b in listed_bundles if not b.endswith(_HANDLED)}
    if unhandled:
        logger.info(f"Leaving out {len(unhandled)} files extract does not convert")
        listed_bundles -= unhandled

    has_audio = any(bundle.endswith(".acb") for bundle in listed_bundles)
    if has_audio:
        state.load_cues()

    skip_db = args.skip_db
    if args.cache:
        logger.warning("--cache is deprecated, use --skip-db")
        skip_db = skip_db or args.cache

    try:
        skip_cache = dbm.sqlite3.open(skip_db, "c") if skip_db else nullcontext()  # noqa: SIM115, entered below
    except sqlite3.DatabaseError:
        logger.error(
            f"{skip_db} is not a skip cache, delete it or point --skip-db at a new file"
        )
        sys.exit(1)

    with skip_cache as cache:
        if cache is not None:
            listed_bundles = {
                b
                for b in listed_bundles
                if cache.get(b.encode()) != state.cache_value(b)
            }

        ok_count, fail_count = run_pools(args, state, listed_bundles, cache)

    # Rebuild from bank sidecars even when the skip cache skips every bank
    audio_dir = os.path.join(args.output, AUDIO_DIR)
    variants = {}
    if has_audio:
        variants = write_aggregate(audio_dir)
    elif args.write_settings:
        variants = collect_variants(audio_dir)

    if args.write_settings:
        settings = {
            "server": game.region,
            "version": "{}.{}.{}".format(*game.version),
            "ambiguous_images": sorted(
                make_image_reference(stem) for stem in state.ambiguous_images
            ),
            "audio_variants": {
                f"{AUDIO_DIR}/{sheet}/{cue}": suffixes
                for sheet, cues in sorted(variants.items())
                for cue, suffixes in sorted(cues.items())
            },
        }
        write_bytes(
            os.path.join(args.output, "settings.json"), json.dumps(settings).encode()
        )

    report_results(ok_count, fail_count)

    if fail_count and args.fail_on_error:
        sys.exit(1)


def run_pools(
    args: ExtractCommand,
    state: State,
    listed_bundles: set[str],
    cache: MutableMapping[bytes, bytes] | None,
) -> tuple[int, int]:
    # Keeps collections in the workers off the heap they share with this process
    gc.collect()
    gc.freeze()

    # Downloads leave workers idle, so default to twice the CPU count.
    workers = args.workers or ((os.cpu_count() or 1) * 2)

    fail_count = 0
    ok_count = 0

    # Largest first, so the slowest bundles don't end up as the tail of a batch
    non_video_bundles = sorted(
        (bundle for bundle in listed_bundles if not bundle.endswith(".usm")),
        key=lambda bundle: state.game.catalog.entries[bundle].size,
        reverse=True,
    )
    heavy_bundles = [b for b in non_video_bundles if is_heavy(b, state)]
    light_bundles = [b for b in non_video_bundles if not is_heavy(b, state)]
    for label, batch, batch_workers in (
        ("heavy", heavy_bundles, max(1, workers // ENCODE_THREADS)),
        ("remaining", light_bundles, workers),
    ):
        if len(batch) == 0:
            continue
        logger.info(
            f"Processing {len(batch)} {label} bundles "
            f"of {len(non_video_bundles)} non-video bundles"
        )
        batch_failed = execute_in_pool(
            batch,
            state,
            cache,
            use_processes=True,
            max_workers=batch_workers,
        )
        ok_count += len(batch) - batch_failed
        fail_count += batch_failed

    video_bundles = [bundle for bundle in listed_bundles if bundle.endswith(".usm")]
    if len(video_bundles) > 0:
        for encoder in state.video_encoders:
            encoder.setup()

        logger.info(f"Processing {len(video_bundles)} video bundles")
        # ffmpeg runs in subprocesses, so threads can share the encoder objects.
        batch_failed = execute_in_pool(
            video_bundles,
            state,
            cache,
            use_processes=False,
            max_workers=5,
        )
        ok_count += len(video_bundles) - batch_failed
        fail_count += batch_failed

    return ok_count, fail_count

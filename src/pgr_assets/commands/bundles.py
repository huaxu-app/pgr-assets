import concurrent.futures
import logging
import os
import sys

from tqdm import tqdm

from pgr_assets.disk import write_bytes
from pgr_assets.game import BlobNotFoundException, Game

from .helpers import BundleCommandArgs, open_game_from_args, selected_bundles

logger = logging.getLogger("pgr-assets")


class State:
    output_dir: str
    game: Game

    def __init__(self, game: Game, output_dir: str):
        self.game = game
        self.output_dir = output_dir


def process(bundle: str, state: State):
    try:
        bundle_data = state.game.fetch(bundle)
        write_bytes(os.path.join(state.output_dir, bundle), bundle_data)
        logger.debug(f"Downloaded {bundle}")
        return bundle
    except BlobNotFoundException as e:
        logger.error(f"Could not resolve {bundle}: {e}")
        return None
    except Exception:
        logger.exception(f"Failed to download {bundle}")
        return None


def execute_in_pool(bundles: list[str], state: State, max_workers: int | None = None):
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(process, bundle, state) for bundle in bundles]
        for future in tqdm(
            concurrent.futures.as_completed(futures), total=len(futures)
        ):
            try:
                future.result()
            except Exception:
                logger.exception("Worker crashed during download")


class BundlesCommand(BundleCommandArgs):
    def configure(self) -> None:
        super().configure()
        self.set_defaults(func=bundles_cmd)


def bundles_cmd(args: BundlesCommand):
    game = open_game_from_args(args)
    state = State(game, args.output)

    # determine all tasks based on flags, use set because we don't want duplicates
    listed_bundles = selected_bundles(args, game.catalog)

    if len(listed_bundles) == 0:
        logger.error("No bundles specified")
        sys.exit(1)

    non_video_bundles = [
        bundle for bundle in listed_bundles if not bundle.endswith(".usm")
    ]
    if len(non_video_bundles) > 0:
        logger.info(f"Processing {len(non_video_bundles)} non-video bundles")
        # Matches the session's 32-connection pool for IO concurrency.
        execute_in_pool(non_video_bundles, state, max_workers=32)

    video_bundles = [bundle for bundle in listed_bundles if bundle.endswith(".usm")]
    if len(video_bundles) > 0:
        logger.info(f"Processing {len(video_bundles)} video bundles")
        execute_in_pool(video_bundles, state, max_workers=5)

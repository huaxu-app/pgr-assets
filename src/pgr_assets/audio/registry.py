from typing import Any

from pgr_assets import extractors
from pgr_assets.audio.paths import sheet_base_name
from pgr_assets.game import BlobNotFoundException, Game, SourceError


class CueSheet:
    id: int
    acb: str
    awb: str

    def __init__(self, id: int, acb: str, awb: str):
        self.id = id
        self.acb = acb
        self.awb = awb
        self.base_name = sheet_base_name(acb)


def load_cue_sheet(game: Game) -> tuple[str, Any]:
    # share/ when the server has it and it loads, client/ otherwise
    error: SourceError = BlobNotFoundException("No audio cue sheet in this build")
    for source in ("share", "client"):
        path = f"assets/temp/bytes/{source}/audio/cuesheet.tab.bytes"
        owner = game.catalog.find_owner(path)
        if owner is None:
            continue

        try:
            return path, game.load(owner)
        except SourceError as failure:
            error = failure

    raise error


def get_cue_references(game: Game):
    path, env = load_cue_sheet(game)
    sheet = extractors.get_text_asset(
        env,
        path,
        allow_binary_table_convert=True,
        game_version=game.version[:2],
    )
    return (line.split(",") for line in sheet.strip().splitlines(keepends=False)[1:])


class CueRegistry:
    cues_by_acb: dict

    def __init__(self):
        self.cues_by_acb = {}

    def init(self, game: Game):
        cue_sheets = {
            int(id): CueSheet(int(id), acb, awb)
            for id, acb, awb, _ in get_cue_references(game)
        }

        # Rekey the dict and use lower(acb) as key
        self.cues_by_acb = {
            cue_sheet.acb.lower(): cue_sheet for cue_sheet in cue_sheets.values()
        }

    def get_cue_sheet(self, acb: str) -> CueSheet | None:
        return self.cues_by_acb.get(acb.lower(), None)

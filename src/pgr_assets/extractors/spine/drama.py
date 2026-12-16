import logging
from dataclasses import dataclass, field

from pgr_assets.asset_paths import SPINE_PREFAB_PREFIX
from pgr_assets.lazyenv import LazyEnv
from pgr_assets.models.tables import Tables
from pgr_assets.tables import TableRow

logger = logging.getLogger("pgr-assets")

DRAMA_BUNDLE = "assets/temp/bytes/client/movie/drama.ab"
ACTOR_TABLE = "avgspineactor.tab.bytes"
STATES_BUNDLE = "assets/temp/bytes/client/movie/drama/spineroleconfigs/animationstates.ab"
STATE_COLUMNS = ("StateId", "BodyAnim", "FaceAnim", "MouthAnim")

# Rigs that were live before drama keep the videos pages already link to
LEGACY_RIGS = ("4_7_spine/",)


@dataclass
class DramaStates:
    idle: str
    # Output name -> animations per track (body, face, mouth)
    animations: dict[str, list[str]] = field(default_factory=dict)


def _leaf(animation: str) -> str:
    return animation.rsplit("/", 1)[-1]


def read_drama_states(env: LazyEnv, version: tuple[int, ...]) -> dict[str, DramaStates]:
    """
    Compositions per prefab name, for every V2 actor with both state tables
    """
    tables = Tables(env, version)
    if not tables.has_bundle(DRAMA_BUNDLE) or not tables.has_bundle(STATES_BUNDLE):
        return {}

    def read(name: str) -> list[TableRow]:
        rows = tables.read_rows(STATES_BUNDLE, name, STATE_COLUMNS)
        return sorted(rows, key=lambda row: row["StateId"])

    states: dict[str, DramaStates] = {}
    actors = tables.read_rows(DRAMA_BUNDLE, ACTOR_TABLE, ("RoleId", "SpinePath", "Version"))
    for actor in actors:
        rig = actor["SpinePath"].lower().removeprefix(SPINE_PREFAB_PREFIX).removesuffix(".prefab")
        body_name, face_name = f"{actor['RoleId']}body.tab.bytes", f"{actor['RoleId']}face.tab.bytes"

        if actor["Version"] != 2 or rig.startswith(LEGACY_RIGS):
            continue
        if not all(tables.has_table(STATES_BUNDLE, x) for x in (body_name, face_name)):
            continue

        body, face = read(body_name), read(face_name)
        # The idle body carries every video's duration
        if not body or not face or not body[0]["BodyAnim"]:
            continue

        idle_body = body[0]["BodyAnim"]
        idle_face = [x for x in (face[0]["FaceAnim"], face[0]["MouthAnim"]) if x]
        entry = DramaStates(_leaf(idle_body))

        for row in face:
            if row["FaceAnim"]:
                entry.animations[_leaf(row["FaceAnim"])] = [
                    x for x in (idle_body, row["FaceAnim"], row["MouthAnim"]) if x
                ]

        for row in body[1:]:
            if row["BodyAnim"]:
                entry.animations[_leaf(row["BodyAnim"]) + "_body"] = [row["BodyAnim"], *idle_face]

        # Several roles can share a rig, the first one in table order wins per key
        shared = states.setdefault(rig, entry)
        if shared is not entry:
            for key, tracks in entry.animations.items():
                shared.animations.setdefault(key, tracks)

    logger.info("Read drama states for %d rigs", len(states))
    return states

import logging
from functools import partial
from typing import Any

from pgr_assets.models.format import WobbleWaterRow, round5
from pgr_assets.models.prefab import Prefab
from pgr_assets.models.unity import read_tree, resolve_reader_key

logger = logging.getLogger("pgr-assets")

WOBBLE_SCRIPT = "XCharacterWobbleWaterController"


def _read_row(tree: dict, node: int, thigh: int, knee: int, ankle: int) -> WobbleWaterRow:
    return {
        "node": node,
        "thigh": thigh,
        "knee": knee,
        "ankle": ankle,
        "fillAmount": round5(tree["FillAmount"]),
        "thighLiftInfluence": round5(tree["ThighLiftInfluence"]),
        "kneeBendInfluence": round5(tree["KneeBendInfluence"]),
        "centerLerpTimeScale": round5(tree["CenterLerpTimeScale"]),
        "maxWobble": round5(tree["MaxWobble"]),
        "wobbleSpeed": round5(tree["WobbleSpeed"]),
        "recovery": round5(tree["Recovery"]),
        "wobblePeriod": round5(tree["WobblePeriod"]),
        "wobbleUVOffsetScale": round5(tree["WobbleUVOffsetScale"]),
        "thighRotationInfluence": round5(tree["ThighRotationInfluence"]),
        "kneeRotationInfluence": round5(tree["KneeRotationInfluence"]),
        "ankleRotationInfluence": round5(tree["AnkleRotationInfluence"]),
    }


def _read_targets(
    prefab: Prefab, component: Any, node: int, tree: dict
) -> dict[int, WobbleWaterRow]:
    name = prefab.nodes[node].name
    thigh = prefab.resolve_node(component, tree["ThighBone"])
    knee = prefab.resolve_node(component, tree["KneeBone"])
    ankle = prefab.resolve_node(component, tree["AnkleBone"])
    # The controller sets nothing without all three
    if thigh is None or knee is None or ankle is None:
        logger.warning(f"{name}: {WOBBLE_SCRIPT} misses a bone, ignored")
        return {}

    renderers: dict[str | None, int] = {
        resolve_reader_key(r.component.object_reader): r.node for r in prefab.renderers
    }
    row = _read_row(tree, node, thigh, knee, ankle)
    targets: dict[int, WobbleWaterRow] = {}
    for raw in tree["TargetRenderers"]:
        target = renderers.get(prefab.resolve_key(component, raw))
        if target is None:
            logger.warning(f"{name}: {WOBBLE_SCRIPT} targets no prefab renderer")
            continue
        targets[target] = row
    return targets


def read_wobble_water(prefab: Prefab) -> dict[int, WobbleWaterRow]:
    """
    Each target renderer's controller, keyed on the renderer's node
    """
    found: dict[int, WobbleWaterRow] = {}
    for node, _, component in prefab.find_components(WOBBLE_SCRIPT):
        rows = read_tree(
            component,
            prefab.nodes[node].name,
            "wobble water",
            partial(_read_targets, prefab, component, node),
        )
        found.update(rows or {})
    return found

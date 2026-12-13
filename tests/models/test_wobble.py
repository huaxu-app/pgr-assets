import unittest
from types import SimpleNamespace
from unittest import mock

from pgr_assets.models.wobble import WOBBLE_SCRIPT, read_wobble_water

FLOATS = (
    "FillAmount",
    "ThighLiftInfluence",
    "KneeBendInfluence",
    "CenterLerpTimeScale",
    "MaxWobble",
    "WobbleSpeed",
    "Recovery",
    "WobblePeriod",
    "WobbleUVOffsetScale",
    "ThighRotationInfluence",
    "KneeRotationInfluence",
    "AnkleRotationInfluence",
)


class FakeComponent:
    def __init__(self, tree: dict):
        self.object_reader = SimpleNamespace(read_typetree=lambda: tree)


class FakePrefab:
    def __init__(self, tree: dict):
        self.nodes = [SimpleNamespace(name=f"n{i}") for i in range(8)]
        self.renderers = [
            SimpleNamespace(
                node=5, component=SimpleNamespace(object_reader=SimpleNamespace(path_id=50))
            )
        ]
        self.component = FakeComponent(tree)

    def find_components(self, *names: str):
        return [(0, WOBBLE_SCRIPT, self.component)] if WOBBLE_SCRIPT in names else []

    def resolve_node(self, component, raw):
        return raw

    def resolve_key(self, component, raw):
        return raw


def tree(**overrides) -> dict:
    return {
        **dict.fromkeys(FLOATS, 0.5),
        "ThighBone": 1,
        "KneeBone": 2,
        "AnkleBone": 3,
        "TargetRenderers": [50, 99],
        **overrides,
    }


@mock.patch(
    "pgr_assets.models.wobble.resolve_reader_key", lambda reader: reader.path_id
)
class ReadWobbleWaterTest(unittest.TestCase):
    def test_keys_the_controller_on_its_target_renderers(self):
        found = read_wobble_water(FakePrefab(tree()))  # type: ignore[arg-type]

        self.assertEqual(list(found), [5])
        self.assertEqual((found[5]["node"], found[5]["knee"]), (0, 2))

    def test_a_missing_bone_binds_nothing(self):
        found = read_wobble_water(FakePrefab(tree(KneeBone=None)))  # type: ignore[arg-type]

        self.assertEqual(found, {})

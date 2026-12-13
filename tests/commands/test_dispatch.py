import unittest
from typing import cast
from unittest import mock

from pgr_assets.commands import bundles as bundles_mod
from pgr_assets.commands import extract as extract_mod
from pgr_assets.commands import models as models_mod
from pgr_assets.commands.helpers import (
    BundleCommandArgs,
    selected_bundles,
)
from pgr_assets.commands.root import Args
from pgr_assets.game import Catalog, Entry


def make_catalog(names: set[str], owners: dict[str, str] | None = None) -> Catalog:
    return Catalog({n: Entry(n, "0" * 40, 1) for n in names}, owners or {})


def _parse(argv) -> BundleCommandArgs:
    # Mirror the real entry point: parse through the top-level Args parser so we
    # exercise the same flattened namespace that __init__.main hands to func().
    # The runtime object is a top-level Args carrying the subcommand's flattened
    # attributes; cast reflects what selected_bundles actually receives.
    return cast(BundleCommandArgs, Args().parse_args(argv))


class DispatchContractTest(unittest.TestCase):
    """Guards the Tap subparser dispatch: the object handed to each ``*_cmd``
    must work with ``selected_bundles`` (see helpers.selected_bundles docstring).
    """

    def test_bundles_dispatch_resolves_selection(self):
        args = _parse(["bundles", "--preset", "global", "--output", "/tmp/o", "foo.ab"])
        # The dispatch target is bundles_cmd, and selection must run on `args`.
        # `func` is injected by Tap's set_defaults, so it's read dynamically.
        self.assertIs(args.func, bundles_mod.bundles_cmd)
        catalog = make_catalog({"foo.ab", "bar.acb"})
        self.assertEqual({"foo.ab"}, selected_bundles(args, catalog))

    def test_models_dispatch_flattens_its_own_attributes(self):
        args = _parse(
            ["models", "--preset", "global", "--scope", "characters", "r1lifu"]
        )
        self.assertIs(args.func, models_mod.models_cmd)
        self.assertEqual(["r1lifu"], args.filters)
        self.assertEqual("characters", args.scope)

    def test_models_default_scope_runs_every_kind(self):
        args = _parse(["models", "--preset", "global", "e3gymnastic"])
        with mock.patch.object(models_mod, "_run_scope") as run:
            args.func(args)
        self.assertEqual(
            ["models", "weapons", "dorm"], [c.args[1] for c in run.call_args_list]
        )

    def test_extract_dispatch_resolves_selection(self):
        args = _parse(["extract", "--preset", "global", "--output", "/tmp/o"])
        self.assertIs(args.func, extract_mod.extract_cmd)
        catalog = make_catalog({"a.acb", "b.ab", "c.usm"})
        # --all-audio selects only the .acb bundle.
        args.all_audio = True
        self.assertEqual({"a.acb"}, selected_bundles(args, catalog))


class SelectedBundlesFilterTest(unittest.TestCase):
    def _args(self, extra):
        return _parse(["bundles", "--output", "/tmp/o", *extra])

    def test_explicit_names_passed_through(self):
        catalog = make_catalog({"x.ab", "y.acb", "z.ab"})
        self.assertEqual(
            {"x.ab", "y.acb"}, selected_bundles(self._args(["x.ab", "y.acb"]), catalog)
        )

    def test_all_audio_filters_acb(self):
        catalog = make_catalog({"a.acb", "b.ab", "c.usm"})
        self.assertEqual({"a.acb"}, selected_bundles(self._args(["--all-audio"]), catalog))

    def test_all_video_filters_usm(self):
        catalog = make_catalog({"a.acb", "b.ab", "c.usm"})
        self.assertEqual({"c.usm"}, selected_bundles(self._args(["--all-video"]), catalog))

    def test_all_selects_everything(self):
        everything = {"a.acb", "b.ab", "c.usm"}
        catalog = make_catalog(everything)
        self.assertEqual(everything, selected_bundles(self._args(["--all"]), catalog))


class LogLevelPositionTest(unittest.TestCase):
    """--log_level must be accepted both before and after the subcommand token, on
    every subcommand."""

    def _level(self, argv):
        return cast(Args, Args().parse_args(argv)).log_level

    def test_after_subcommand(self):
        self.assertEqual(
            "debug",
            self._level(["extract", "--output", "/tmp/o", "--log-level", "debug"]),
        )

    def test_before_subcommand_not_clobbered(self):
        # The subparser's SUPPRESS default must not overwrite the value parsed before
        # the subcommand.
        self.assertEqual(
            "debug",
            self._level(["--log-level", "debug", "extract", "--output", "/tmp/o"]),
        )

    def test_absent_defaults_to_none(self):
        self.assertIsNone(self._level(["extract", "--output", "/tmp/o"]))

    def test_after_subcommand_on_list_and_spines(self):
        for cmd in (
            ["list", "--log-level", "warning"],
            ["spines", "--output", "/tmp/o", "--log-level", "warning"],
        ):
            self.assertEqual("warning", self._level(cmd))


class LocalClientFlagsTest(unittest.TestCase):
    """
    The local client flags are flattened onto the top-level Args like every other
    subcommand attribute
    """

    def test_flags_flatten_onto_args(self):
        args = _parse(["bundles", "--game-dir", "/games/pgr", "--output", "/tmp/o"])
        self.assertEqual("/games/pgr", args.game_dir)


if __name__ == "__main__":
    unittest.main()

import os
import sys

from .helpers import BaseArgs, filter_bundles, highlight, open_game_from_args


class ListCommand(BaseArgs):
    patterns: list[str]  # case-insensitive substring filters, AND-combined

    def configure(self) -> None:
        super().configure()
        self.add_argument(
            "patterns",
            nargs="*",
            help="Only print bundles containing all of these (case-insensitive substring)",
        )
        self.set_defaults(func=list_cmd)


def list_cmd(args: ListCommand):
    game = open_game_from_args(args)

    # Color matches only on a TTY (like grep --color=auto), so piping stays clean.
    use_color = (
        bool(args.patterns) and sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    )

    for bundle in filter_bundles(game.catalog.entries, args.patterns):
        print(highlight(bundle, args.patterns) if use_color else bundle)

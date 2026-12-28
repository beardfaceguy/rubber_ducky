"""The ``--version`` option shared by the commands."""

import argparse
from importlib.metadata import version


def add_version_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version('rubber-ducky')}",
        help="print the installed version and exit",
    )

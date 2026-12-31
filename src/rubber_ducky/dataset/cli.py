"""The ``rubber-ducky-dataset`` command."""

import sqlite3
import sys
from argparse import Namespace
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from rubber_ducky.core.cli import CliInputError, JsonArgumentParser, emit
from rubber_ducky.core.version import add_version_option
from rubber_ducky.dataset.config import (
    Payload,
    PrivacyConfig,
    load_dataset_config,
)
from rubber_ducky.dataset.export import corpus_stats, export_reviews


def _build_parser() -> JsonArgumentParser:
    parser = JsonArgumentParser(prog="rubber-ducky-dataset")
    add_version_option(parser)
    commands = parser.add_subparsers(dest="command", required=True)

    settings = commands.add_parser("settings", help="show the settings in effect")
    settings.set_defaults(run=_settings)

    export = commands.add_parser(
        "export", help="write the finished reviews of projects to a new file"
    )
    export.add_argument("--workspace", type=Path, action="append")
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--issues-only", action="store_true")
    export.add_argument(
        "--no-scrub", action="store_true", help="keep secrets and personal details"
    )
    export.add_argument(
        "--payload",
        type=Payload,
        choices=list(Payload),
        default=Payload.FULL,
        help="hash: leave out the reviewed diffs and plans",
    )
    export.set_defaults(run=_export)

    stats = commands.add_parser("stats", help="count and measure the entries of a file")
    stats.add_argument("corpus", type=Path, nargs="?")
    stats.set_defaults(run=_stats)
    return parser


def _settings(_arguments: Namespace) -> dict[str, Any]:
    return load_dataset_config().model_dump(mode="json")


def _export(arguments: Namespace) -> dict[str, Any]:
    if arguments.output.exists():
        raise CliInputError(f"{arguments.output} already exists")
    return export_reviews(
        arguments.workspace or [Path.cwd()],
        arguments.output,
        PrivacyConfig(scrub=not arguments.no_scrub, payload=arguments.payload),
        issues_only=arguments.issues_only,
    )


def _stats(arguments: Namespace) -> dict[str, Any]:
    return corpus_stats(arguments.corpus or load_dataset_config().corpus_path)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        arguments = _build_parser().parse_args(argv)
        emit({"ok": True, **arguments.run(arguments)})
        return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        emit(
            {"ok": False, "error": str(error), "error_type": type(error).__name__},
            stream=sys.stderr,
        )
        return 2


def run() -> None:
    raise SystemExit(main())

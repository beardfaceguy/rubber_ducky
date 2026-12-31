"""The ``rubber-ducky-measure`` command."""

import sys
from argparse import Namespace
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from rubber_ducky.core.cli import JsonArgumentParser, emit
from rubber_ducky.core.version import add_version_option
from rubber_ducky.measure.cases import check_cases
from rubber_ducky.measure.report import build_report
from rubber_ducky.measure.text import report_text


def _build_parser() -> JsonArgumentParser:
    parser = JsonArgumentParser(prog="rubber-ducky-measure")
    add_version_option(parser)
    commands = parser.add_subparsers(dest="command", required=True)

    report = commands.add_parser(
        "report", help="how past reviews ended and the tokens they used"
    )
    report.add_argument(
        "--workspace",
        type=Path,
        action="append",
        help="a project with a review journal; may be repeated (default: this folder)",
    )
    _add_format_option(report)
    report.set_defaults(run=_report)

    check = commands.add_parser("check-cases", help="check a folder of test cases")
    check.add_argument("--cases", type=Path, required=True)
    check.set_defaults(run=_check_cases)
    return parser


def _add_format_option(parser: JsonArgumentParser) -> None:
    parser.add_argument("--format", choices=("json", "text"), default="json")


def _report(arguments: Namespace) -> None:
    report = build_report(arguments.workspace or [Path.cwd()])
    _print(arguments, report, report_text)


def _check_cases(arguments: Namespace) -> None:
    emit({"ok": True, **check_cases(arguments.cases)})


def _print(
    arguments: Namespace,
    result: dict[str, Any],
    as_text: Callable[[dict[str, Any]], str],
) -> None:
    if arguments.format == "text":
        sys.stdout.write(as_text(result))
    else:
        emit({"ok": True, **result})


def main(argv: Sequence[str] | None = None) -> int:
    try:
        arguments = _build_parser().parse_args(argv)
        arguments.run(arguments)
        return 0
    except Exception as error:  # noqa: BLE001 - CLI boundary must emit JSON.
        emit(
            {"ok": False, "error": str(error), "error_type": type(error).__name__},
            stream=sys.stderr,
        )
        # Every input error of this command is a ValueError.
        return 2 if isinstance(error, ValueError) else 5


def run() -> None:
    raise SystemExit(main())

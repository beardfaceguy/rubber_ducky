"""The ``rubber-ducky-measure`` command."""

import sys
from argparse import Namespace
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from rubber_ducky.core.cli import CliInputError, JsonArgumentParser, emit, parse_options
from rubber_ducky.core.reviewer_config import ReviewerModelConfig, load_reviewer_config
from rubber_ducky.core.version import add_version_option
from rubber_ducky.measure.cases import check_cases, load_cases, unchecked_cases
from rubber_ducky.measure.report import build_report
from rubber_ducky.measure.run import estimate, open_run, run_cases, unmatched
from rubber_ducky.measure.scores import compare, score
from rubber_ducky.measure.store import Judgement, ResultsStore
from rubber_ducky.measure.text import report_text, results_text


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

    run_command = commands.add_parser(
        "run", help="review the test cases with one model; without --yes, only estimate"
    )
    run_command.add_argument("--cases", type=Path, required=True)
    run_command.add_argument("--results", type=Path, required=True)
    for prefix in ("", "matcher-"):
        run_command.add_argument(f"--{prefix}provider", required=True)
        run_command.add_argument(f"--{prefix}model", required=True)
        run_command.add_argument(f"--{prefix}api-key-env")
        run_command.add_argument(
            f"--{prefix}option", action="append", default=[], metavar="KEY=JSON"
        )
    run_command.add_argument("--repeat", type=_positive, default=3)
    run_command.add_argument(
        "--yes", action="store_true", help="make the calls, which cost money"
    )
    run_command.set_defaults(run=_run)

    judgements = commands.add_parser(
        "judgements", help="list what the matcher made of each concern"
    )
    judgements.add_argument("--results", type=Path, required=True)
    judgements.add_argument(
        "--unchecked", action="store_true", help="only those a person should look at"
    )
    judgements.set_defaults(run=_judgements)

    rule = commands.add_parser("rule", help="overrule the matcher on one concern")
    rule.add_argument("--results", type=Path, required=True)
    rule.add_argument("judgement_id", type=int)
    ruling = rule.add_mutually_exclusive_group(required=True)
    ruling.add_argument("--bug", metavar="BUG_ID", help="it describes this known bug")
    ruling.add_argument(
        "--real", action="store_true", help="it is right, but about another bug"
    )
    ruling.add_argument("--false-alarm", action="store_true", help="it is wrong")
    rule.set_defaults(run=_rule)

    results = commands.add_parser("results", help="the numbers of one or more runs")
    results.add_argument("--results", type=Path, action="append", required=True)
    _add_format_option(results)
    results.set_defaults(run=_results)
    return parser


def _add_format_option(parser: JsonArgumentParser) -> None:
    parser.add_argument("--format", choices=("json", "text"), default="json")


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise ValueError(text)
    return number


def _report(arguments: Namespace) -> None:
    report = build_report(arguments.workspace or [Path.cwd()])
    _print(arguments, report, report_text)


def _check_cases(arguments: Namespace) -> None:
    emit({"ok": True, **check_cases(arguments.cases)})


def _run(arguments: Namespace) -> None:
    case_set = load_cases(arguments.cases)
    reviewer = _model(arguments, "")
    matcher = _model(arguments, "matcher_")
    _check_keys(arguments, reviewer, matcher)
    folder = arguments.results.resolve()
    if not arguments.yes:
        done, waiting = set(), []
        if folder.exists() and any(folder.iterdir()):
            store = open_run(case_set, folder, reviewer, matcher, arguments.repeat)
            done = {(record.case_id, record.repeat) for record in store.reviews()}
            waiting = [item.case_id for item in unmatched(store)]
        emit(
            {
                "ok": True,
                "started": False,
                "estimate": estimate(case_set, arguments.repeat, done, waiting),
                "unchecked_cases": unchecked_cases(case_set),
            }
        )
        return
    store = open_run(case_set, folder, reviewer, matcher, arguments.repeat)
    run_cases(case_set, store, reviewer, matcher)
    reviews = store.reviews()
    failed = sum(record.error_type is not None for record in reviews)
    emit(
        {
            "ok": True,
            "started": True,
            "results": str(folder),
            "finished": len(reviews) - failed,
            "failed": failed,
            "unjudged": len(unmatched(store)),
        }
    )


def _model(arguments: Namespace, prefix: str) -> ReviewerModelConfig:
    values = vars(arguments)
    return load_reviewer_config(
        provider=values[f"{prefix}provider"],
        model=values[f"{prefix}model"],
        api_key_env=values[f"{prefix}api_key_env"],
        options=parse_options(values[f"{prefix}option"]),
    )


def _check_keys(
    arguments: Namespace, reviewer: ReviewerModelConfig, matcher: ReviewerModelConfig
) -> None:
    """Refuse to send one key to two places unless both options name it."""

    named = arguments.api_key_env and arguments.matcher_api_key_env
    same_place = (reviewer.provider, reviewer.options.get("base_url")) == (
        matcher.provider,
        matcher.options.get("base_url"),
    )
    key = reviewer.api_key_env
    if named or same_place or key is None or key != matcher.api_key_env:
        return
    raise CliInputError(
        f"the reviewer and the matcher have different providers or addresses, but both "
        f"would get the key in {key}; name each key with --api-key-env and "
        "--matcher-api-key-env"
    )


def _judgements(arguments: Namespace) -> None:
    store = ResultsStore.open(arguments.results)
    listed = store.judgements()
    if arguments.unchecked:
        listed = [
            item
            for item in listed
            if item.ruling is None
            and (item.kind == "blocking" or item.outcome == "unjudged")
        ]
        listed.sort(key=lambda item: item.outcome != "unjudged")
    emit({"ok": True, "judgements": [_describe(store, item) for item in listed]})


def _rule(arguments: Namespace) -> None:
    store = ResultsStore.open(arguments.results)
    if arguments.bug is not None:
        ruling = "bug"
    else:
        ruling = "real" if arguments.real else "false_alarm"
    judgement = store.rule(arguments.judgement_id, ruling, arguments.bug)
    emit({"ok": True, "judgement": _describe(store, judgement)})


def _describe(store: ResultsStore, judgement: Judgement) -> dict[str, Any]:
    (case,) = [case for case in store.settings.cases if case.id == judgement.case_id]
    description = asdict(judgement)
    del description["usage"]
    return {**description, "group": case.group, "known_bugs": case.bugs}


def _results(arguments: Namespace) -> None:
    scores = [score(ResultsStore.open(folder)) for folder in arguments.results]
    result = {"runs": scores}
    if len(scores) > 1:
        result |= compare(scores)
    _print(arguments, result, results_text)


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
    except KeyboardInterrupt:
        emit(
            {
                "ok": False,
                "error": "interrupted; a test run continues with the same command",
                "error_type": "KeyboardInterrupt",
            },
            stream=sys.stderr,
        )
        return 5
    except Exception as error:  # noqa: BLE001 - CLI boundary must emit JSON.
        emit(
            {"ok": False, "error": str(error), "error_type": type(error).__name__},
            stream=sys.stderr,
        )
        # Every input error of this command is a ValueError.
        return 2 if isinstance(error, ValueError) else 5


def run() -> None:
    raise SystemExit(main())

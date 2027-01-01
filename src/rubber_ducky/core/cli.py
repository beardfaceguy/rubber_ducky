"""Generic JSON command-line interface builder for durable reviews.

Domains bind their concrete request/rebuttal models and service via
``build_main``; the parsing, journaling dispatch, and stable JSON error
contract are shared.
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

from pydantic import BaseModel, ValidationError

from rubber_ducky_protocol.lifecycle import (
    InvalidTransition,
    ReviewState,
    expected_event_type,
)
from rubber_ducky_protocol.models import (
    ClosureResponse,
    EscalationSummary,
    HumanDecision,
    RebuttalBase,
    ReviewRequestBase,
    ReviewResponse,
)
from rubber_ducky.core.persistence import PersistenceConflict, ReviewNotFound
from rubber_ducky.core.reviewer_config import (
    ReviewerConfigurationError,
    load_reviewer_config,
)
from rubber_ducky.core.service import ReviewService
from rubber_ducky.core.usage import UsageRecorder
from rubber_ducky.core.version import add_version_option
from rubber_ducky.dataset.capture import capture_finished


class CliInputError(ValueError):
    """Raised for command syntax or input-document errors."""


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliInputError(message)


def _build_parser(prog: str) -> JsonArgumentParser:
    parser = JsonArgumentParser(prog=prog)
    add_version_option(parser)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command", required=True)

    start = commands.add_parser("start")
    start.add_argument("thread_id")
    start.add_argument("slug")
    start.add_argument("--input", required=True)

    status = commands.add_parser("status")
    status.add_argument("thread_id")

    for name in ("respond", "rebut", "respond-closure", "resume", "resolve"):
        event = commands.add_parser(name)
        event.add_argument("thread_id")
        event.add_argument("event_id")
        event.add_argument("--input", required=True)

    review = commands.add_parser("review")
    review.add_argument("thread_id")
    review.add_argument("event_id")
    review.add_argument("--provider")
    review.add_argument("--model")
    review.add_argument("--api-key-env")
    review.add_argument("--option", action="append", default=[])
    return parser


def _read_model(path: str, model: type[BaseModel]) -> BaseModel:
    try:
        text = (
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )
        payload = json.loads(text)
    except (OSError, json.JSONDecodeError) as error:
        raise CliInputError(str(error)) from error
    return model.model_validate(payload)


def _result(thread_id: str, state: ReviewState) -> dict[str, Any]:
    return {
        "ok": True,
        "thread_id": thread_id,
        "state": state.model_dump(mode="json"),
        "expected_event": expected_event_type(state.status),
    }


def _with_usage(
    payload: dict[str, Any],
    usage_recorder: UsageRecorder,
) -> dict[str, Any]:
    """Add token usage, unless the command called no model."""

    usage = usage_recorder.usage
    return payload if usage is None else {**payload, "usage": usage.model_dump()}


def _emit_error(error: Exception, usage_recorder: UsageRecorder) -> None:
    payload = {"ok": False, "error": str(error), "error_type": type(error).__name__}
    emit(_with_usage(payload, usage_recorder), stream=sys.stderr)


def parse_options(values: list[str]) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for value in values:
        key, separator, raw_value = value.partition("=")
        if not separator or not key:
            raise CliInputError("--option must use KEY=JSON")
        try:
            options[key] = json.loads(raw_value)
        except json.JSONDecodeError as error:
            raise CliInputError(f"invalid JSON for option {key!r}: {error}") from error
    return options


def emit(payload: dict[str, Any], *, stream: TextIO | None = None) -> None:
    output = sys.stdout if stream is None else stream
    output.write(json.dumps(payload, sort_keys=True) + "\n")


def build_main(
    *,
    prog: str,
    request_model: type[ReviewRequestBase],
    rebuttal_model: type[RebuttalBase],
    service_factory: Callable[[Path], ReviewService],
    require_new_review_id: bool = False,
) -> Callable[[Sequence[str] | None], int]:
    """Return a ``main`` bound to one domain's models and service."""

    def main(argv: Sequence[str] | None = None) -> int:
        usage_recorder = UsageRecorder()
        try:
            arguments = _build_parser(prog).parse_args(argv)
            service = service_factory(arguments.workspace.resolve())
            if arguments.command == "start":
                request = _read_model(arguments.input, request_model)
                state = service.start(arguments.thread_id, arguments.slug, request)
            elif arguments.command == "status":
                state = service.status(arguments.thread_id)
            elif arguments.command == "review":
                if require_new_review_id and service.store.has_event_id(
                    arguments.thread_id, arguments.event_id
                ):
                    raise CliInputError(
                        f"event ID {arguments.event_id!r} is already used "
                        f"in thread {arguments.thread_id!r}"
                    )
                config = load_reviewer_config(
                    provider=arguments.provider,
                    model=arguments.model,
                    api_key_env=arguments.api_key_env,
                    options=parse_options(arguments.option),
                )
                state = service.generate_review(
                    arguments.thread_id,
                    arguments.event_id,
                    config,
                    usage_recorder=usage_recorder,
                )
            else:
                model = {
                    "respond": ReviewResponse,
                    "rebut": rebuttal_model,
                    "respond-closure": ClosureResponse,
                    "resume": EscalationSummary,
                    "resolve": HumanDecision,
                }[arguments.command]
                event = _read_model(arguments.input, model)
                state = service.submit(arguments.thread_id, arguments.event_id, event)
            if arguments.command != "status":
                capture_finished(lambda: service, arguments.thread_id, state)
            emit(_with_usage(_result(arguments.thread_id, state), usage_recorder))
            return 0
        except ReviewNotFound as error:
            _emit_error(error, usage_recorder)
            return 3
        except (PersistenceConflict, InvalidTransition) as error:
            _emit_error(error, usage_recorder)
            return 4
        except (
            CliInputError,
            ReviewerConfigurationError,
            ValidationError,
            ValueError,
        ) as error:
            _emit_error(error, usage_recorder)
            return 2
        except Exception as error:  # noqa: BLE001 - CLI boundary must emit JSON.
            _emit_error(error, usage_recorder)
            return 5

    return main

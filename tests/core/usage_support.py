"""Run one review against a stand-in provider and look at its usage."""

import json
from pathlib import Path

import pytest

from rubber_ducky.code.cli import main as code_main
from rubber_ducky.code.models import ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.reviewer_config import (
    ProviderDefinition,
    ReviewerModelConfig,
    ReviewerModelFactory,
)
from tests.provider_server import provider_server

FULL_USAGE = {
    "input_tokens": 10,
    "output_tokens": 5,
    "cache_read_input_tokens": 100,
    "cache_creation_input_tokens": 7,
}


def call_usage(input_tokens, output_tokens, cache_read, cache_write):
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
    }


FULL_CALL = call_usage(10, 5, 100, 7)
UNKNOWN_CALL = call_usage(None, None, None, None)


def usage(model_calls, *totals, calls=None):
    """Expected usage; the list of a single call follows from the totals."""

    counts = call_usage(*totals)
    if model_calls == 1:
        calls = [counts]
    return {"model_calls": model_calls, **counts, "calls": calls}


@pytest.fixture(autouse=True)
def provider_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER_KEY", "offline")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def service(tmp_path: Path) -> CodeReviewService:
    service = CodeReviewService(tmp_path)
    service.start(
        "thread",
        "usage",
        ReviewRequest(
            task_id="USAGE",
            title="Report usage",
            proposed_solution="Read the provider's counts.",
            relevant_diff="+usage",
        ),
    )
    return service


def review_arguments(workspace, base_url, provider="anthropic", options=()):
    arguments = [
        "--workspace", str(workspace), "review", "thread", "review-1",
        "--provider", provider, "--model", "offline-model",
        "--option", f'base_url="{base_url}"', "--option", "max_retries=0",
    ]
    for option in options:
        arguments += ["--option", option]
    return arguments


def run_review(service, capsys, *replies, main=code_main, **kwargs):
    """Run ``review`` against the replies; return (exit code, output JSON)."""

    with provider_server(*replies) as server:
        code = main(
            review_arguments(service.workspace_root, server.base_url, **kwargs)
        )
    assert len(server.requests) == len(replies)
    captured = capsys.readouterr()
    return code, json.loads(captured.err if code else captured.out)


def local_review(service, model, recorder):
    return service.generate_review(
        "thread",
        "review-1",
        ReviewerModelConfig(provider="local", model="offline-model"),
        factory=ReviewerModelFactory(
            {
                "local": ProviderDefinition(
                    lambda _config, _credential: model, requires_credential=False
                )
            }
        ),
        environment={},
        usage_recorder=recorder,
    )

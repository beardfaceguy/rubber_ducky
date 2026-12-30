"""Token counts for the model calls behind one generated review.

A count the provider did not report is ``None``, never 0. These counts stay
out of ``ReviewResponse``: the model fills that schema in and could invent them.
"""

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict


class CallUsage(BaseModel):
    """Token counts for one model call; ``None`` means unknown.

    ``input_tokens`` leaves out cached tokens, so the whole prompt is
    ``input_tokens + cache_read_tokens + cache_write_tokens``.
    """

    model_config = ConfigDict(frozen=True)

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None


class ReviewUsage(CallUsage):
    """Totals over every model call, and the counts of each call in order.

    ``calls`` is ``None`` when only the totals were stored.
    """

    model_calls: int | None = None
    calls: tuple[CallUsage, ...] | None = None

    def to_metadata(self) -> dict[str, str]:
        """Return event metadata, leaving unknown counts out.

        A single call is left out too: it equals the totals, and versions
        before 0.4.0 cannot read a review that has ``calls``.
        """

        metadata = {
            key: str(count)
            for key, count in self.model_dump(exclude={"calls"}).items()
            if count is not None
        }
        if self.calls is not None and len(self.calls) > 1:
            metadata["calls"] = json.dumps([call.model_dump() for call in self.calls])
        return metadata

    @classmethod
    def from_metadata(cls, metadata: Mapping[str, str]) -> "ReviewUsage":
        totals = cls.model_validate(
            {key: metadata[key] for key in _TOTALS if key in metadata}
        )
        calls = None
        if "calls" in metadata:
            calls = json.loads(metadata["calls"])
        elif totals.model_calls == 1:
            calls = [totals.model_dump(include=set(_TOKEN_COUNTS))]
        return cls.model_validate({**totals.model_dump(), "calls": calls})


USAGE_METADATA_KEYS = frozenset(ReviewUsage.model_fields)
_TOKEN_COUNTS = tuple(CallUsage.model_fields)
_TOTALS = ("model_calls", *_TOKEN_COUNTS)


class UsageRecorder:
    """Collects usage for one review, including one that ends in an error."""

    def __init__(self) -> None:
        self._calls: list[CallUsage] = []
        self._stored: ReviewUsage | None = None

    @contextmanager
    def model_call(self) -> Iterator[RunnableConfig]:
        """Count one model call; invoke the model with the yielded config.

        The call counts even when it raises. Its token counts are unknown
        unless the provider's reply arrived.
        """

        reader = _ReplyUsageReader()
        try:
            yield {"callbacks": [reader]}
        finally:
            self._calls.append(reader.usage)

    def restore(self, usage: ReviewUsage) -> None:
        """Report the usage stored with an event that is not generated again."""

        self._stored = usage

    @property
    def usage(self) -> ReviewUsage | None:
        """Return totals and calls, or ``None`` when no model was called."""

        if self._stored is not None:
            return self._stored
        if not self._calls:
            return None
        totals: dict[str, int | None] = {"model_calls": len(self._calls)}
        for key in _TOKEN_COUNTS:
            counts = [getattr(call, key) for call in self._calls]
            totals[key] = None if None in counts else sum(counts)
        return ReviewUsage(**totals, calls=tuple(self._calls))


class _ReplyUsageReader(BaseCallbackHandler):
    """Reads the counts from a provider's reply.

    LangChain runs this callback before it parses the answer, so a reply that
    fails the review schema is still counted.
    """

    def __init__(self) -> None:
        self.usage = CallUsage()

    def on_llm_end(self, response: LLMResult, **_kwargs: Any) -> None:
        message = getattr(response.generations[0][0], "message", None)
        metadata = getattr(message, "response_metadata", None) or {}
        provider = metadata.get("model_provider")
        if provider == "anthropic":
            self.usage = _anthropic_usage(metadata.get("usage"))
        elif provider in ("openai", "openrouter"):
            self.usage = _inclusive_usage(getattr(message, "usage_metadata", None))

    def on_llm_error(self, error: BaseException, **_kwargs: Any) -> None:
        self.usage = _usage_from_error(error)


def _usage_from_error(error: BaseException) -> CallUsage:
    """Read the usage of a chat completion that the OpenAI package refused.

    It refuses an answer that was cut off or filtered. LangChain attaches the
    HTTP response to that error; failed requests have one too, without usage.
    """

    try:
        raw = error.response.json()["usage"]  # type: ignore[attr-defined]
        details = raw.get("prompt_tokens_details") or {}
        return _inclusive_usage(
            {
                "input_tokens": raw.get("prompt_tokens"),
                "output_tokens": raw.get("completion_tokens"),
                "input_token_details": {
                    "cache_read": details.get("cached_tokens"),
                    "cache_creation": details.get("cache_write_tokens"),
                },
            }
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return CallUsage()


def _anthropic_usage(raw: Mapping[str, Any] | None) -> CallUsage:
    """Read Anthropic's own usage, whose input count excludes cached tokens.

    LangChain's ``usage_metadata`` adds the cached tokens to the input count
    and turns missing usage into 0.
    """

    raw = raw or {}
    return CallUsage(
        input_tokens=raw.get("input_tokens"),
        output_tokens=raw.get("output_tokens"),
        cache_read_tokens=raw.get("cache_read_input_tokens"),
        cache_write_tokens=raw.get("cache_creation_input_tokens"),
    )


def _inclusive_usage(metadata: Mapping[str, Any] | None) -> CallUsage:
    """Read OpenAI or OpenRouter usage, whose input count includes cached tokens.

    The raw usage is not on the message for OpenRouter or for OpenAI's
    Responses API, so this reads LangChain's version. LangChain turns a missing
    total into 0, so 0 is treated as unknown.
    """

    metadata = metadata or {}
    details = metadata.get("input_token_details") or {}
    cache_read = _cache_count(details, "cache_read")
    cache_write = _cache_count(details, "cache_creation")
    total_input = metadata.get("input_tokens") or None
    input_tokens = None
    if total_input is not None and cache_read is not None:
        # Providers leave out cache writes when they don't charge for them
        # separately; those tokens are ordinary input.
        uncached = total_input - cache_read - (cache_write or 0)
        input_tokens = uncached if uncached >= 0 else None
    return CallUsage(
        input_tokens=input_tokens,
        output_tokens=metadata.get("output_tokens") or None,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
    )


def _cache_count(details: Mapping[str, Any], name: str) -> int | None:
    # langchain-openai prefixes these keys for its priority and flex tiers.
    for key in (name, f"priority_{name}", f"flex_{name}"):
        if details.get(key) is not None:
            return details[key]
    return None

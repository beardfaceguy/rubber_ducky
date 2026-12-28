"""Structured answers from Claude models that reject a forced tool call.

LangChain asks Claude for structured output by forcing a tool call. Newer Claude
models refuse that request, so they are asked for JSON that follows the schema.
They also always think first, and the thinking counts toward the output limit.
"""

import json
from typing import Any

from langchain_core.messages import BaseMessage
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel

from rubber_ducky.core.adapters import StructuredOutputModel

# LangChain allows only 4096 tokens for a model name it doesn't know, such as a
# gateway's "claude-opus-5.6". The Anthropic SDK refuses limits much higher than
# this one unless a timeout is set as well.
DEFAULT_MAX_TOKENS = 16_000

# https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools
_NO_FORCED_TOOL_CALLS = (
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5-1",
    "claude-mythos-5-2",
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
)


class UnusableReviewerAnswer(RuntimeError):
    """Raised when the provider says the model's answer is not complete."""


def rejects_forced_tool_calls(model_name: str) -> bool:
    # Anthropic writes "claude-opus-5-6"; some gateways write "claude-opus-5.6".
    return model_name.replace(".", "-").startswith(_NO_FORCED_TOOL_CALLS)


class JsonOutputModel:
    """Asks a LangChain Anthropic model for JSON output, not a tool call."""

    def __init__(self, model: StructuredOutputModel) -> None:
        self._model = model

    def with_structured_output(
        self,
        schema: type[BaseModel],
        **kwargs: Any,
    ) -> Runnable[Any, Any]:
        runnable = self._model.with_structured_output(
            _with_every_property_required(schema.model_json_schema()),
            method="json_schema",
            include_raw=True,
            **kwargs,
        )
        return runnable | RunnableLambda(lambda output: _answer(output["raw"]))


def _with_every_property_required(schema: dict[str, Any]) -> dict[str, Any]:
    """Return the schema with no optional properties.

    The model writes required properties in the schema's order, but may put an
    optional one anywhere, and the verdict must come after the concerns.
    """

    objects = [schema, *schema.get("$defs", {}).values()]
    for definition in objects:
        if "properties" in definition:
            definition["required"] = list(definition["properties"])
    return schema


def _answer(message: BaseMessage) -> object:
    """Return the parsed answer, or its text for the caller to reject."""

    stop_reason = message.response_metadata.get("stop_reason")
    if stop_reason == "max_tokens":
        raise UnusableReviewerAnswer(
            "the reviewer model reached its output limit before it finished; "
            "raise reviewer.options.max_tokens"
        )
    if stop_reason == "refusal":
        raise UnusableReviewerAnswer("the reviewer model declined to answer")
    try:
        return json.loads(message.text)
    except json.JSONDecodeError:
        return message.text

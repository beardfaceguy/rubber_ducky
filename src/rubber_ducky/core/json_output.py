"""Structured answers read from the model's raw reply.

LangChain asks Claude for structured output by forcing a tool call. Newer Claude
models refuse that request, so they are asked for JSON that follows the schema.
They also always think first, and the thinking counts toward the output limit.

OpenAI models are asked for JSON anyway, but the OpenAI package checks it before
LangChain reports the reply, so a bad answer would lose its token counts.
"""

import json
from typing import Any

from langchain_core.messages import BaseMessage
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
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


def supports_openai_json_output(model_name: str) -> bool:
    # LangChain falls back to a tool call for these older models.
    return model_name != "gpt-4" and not model_name.startswith(("gpt-3", "gpt-4-"))


class JsonOutputModel:
    """Asks a LangChain model for JSON output, and checks the reply itself.

    ``output_options`` are added to every ``with_structured_output`` call.
    """

    def __init__(self, model: StructuredOutputModel, **output_options: Any) -> None:
        self._model = model
        self._output_options = output_options

    def with_structured_output(
        self,
        schema: type[BaseModel],
        **kwargs: Any,
    ) -> Runnable[Any, Any]:
        runnable = self._model.with_structured_output(
            _with_every_property_required(schema.model_json_schema()),
            method="json_schema",
            include_raw=True,
            **self._output_options,
            **kwargs,
        )

        def answer(messages: Any, config: RunnableConfig) -> object:
            try:
                output = runnable.invoke(messages, config)
            except Exception as error:
                stop_reason = _OPENAI_STOP_ERRORS.get(type(error).__name__)
                if stop_reason is None:
                    raise
                raise _unusable(stop_reason) from error
            return _answer(output["raw"])

        return RunnableLambda(answer)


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


_CUT_OFF = (
    "the reviewer model reached its output limit before it finished; "
    "set or raise reviewer.options.max_tokens"
)
_UNUSABLE = {
    "max_tokens": _CUT_OFF,
    "max_output_tokens": _CUT_OFF,
    "refusal": "the reviewer model declined to answer",
    "content_filter": "the provider's content filter stopped the reviewer's answer",
}
# The OpenAI package raises these for chat completions. It is an optional
# dependency, so they are recognised by name.
_OPENAI_STOP_ERRORS = {
    "LengthFinishReasonError": "max_tokens",
    "ContentFilterFinishReasonError": "content_filter",
}


def _unusable(stop_reason: str) -> UnusableReviewerAnswer:
    explanation = _UNUSABLE.get(
        stop_reason, f"the reviewer model stopped before it finished: {stop_reason}"
    )
    return UnusableReviewerAnswer(explanation)


def _answer(message: BaseMessage) -> object:
    """Return the parsed answer, or its text for the caller to reject."""

    metadata = message.response_metadata
    if metadata.get("stop_reason") in _UNUSABLE:
        raise _unusable(metadata["stop_reason"])
    if metadata.get("status") == "incomplete":  # OpenAI's Responses API
        details = metadata.get("incomplete_details") or {}
        raise _unusable(details.get("reason") or "unknown reason")
    if _is_openai_refusal(message):
        raise _unusable("refusal")
    try:
        return json.loads(message.text)
    except json.JSONDecodeError:
        return message.text


def _is_openai_refusal(message: BaseMessage) -> bool:
    if message.additional_kwargs.get("refusal"):
        return True
    return isinstance(message.content, list) and any(
        isinstance(block, dict) and block.get("type") == "refusal"
        for block in message.content
    )

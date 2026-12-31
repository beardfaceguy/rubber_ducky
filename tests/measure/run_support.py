"""Stand-in reviewer and matcher models, and the settings to run them."""

import pytest
from langchain_core.runnables import RunnableLambda

from rubber_ducky.core import reviewer_config
from rubber_ducky.core.reviewer_config import ProviderDefinition
from rubber_ducky.measure.matcher import Match


def review(*blocking: str, suggestions=()) -> dict:
    return {
        "round": 1,
        "position": "PARTIAL" if blocking else "AGREE",
        "blocking_concerns": [
            {"id": f"B{number}", "kind": "blocking", "text": text}
            for number, text in enumerate(blocking, 1)
        ],
        "suggestions": [
            {"id": f"S{number}", "kind": "suggestion", "text": text}
            for number, text in enumerate(suggestions, 1)
        ],
        "verdict": "REVISE" if blocking else "APPROVE",
    }


class StandIns:
    """Answers by case for the reviewer, and by concern text for the matcher.

    An answer that is an exception is raised. ``on_review`` is called with the
    number of each review call before it is answered.
    """

    def __init__(self) -> None:
        self.reviews: dict[str, object] = {}
        self.matches: dict[str, object] = {}
        self.review_prompts: list[str] = []
        self.match_prompts: list[str] = []
        self.reviewed: list[str] = []
        self.on_review = lambda _number: None

    def with_structured_output(self, schema, **_kwargs):
        return RunnableLambda(self._match if schema is Match else self._review)

    def _review(self, messages) -> object:
        prompt = "\n".join(message.content for message in messages)
        self.review_prompts.append(prompt)
        self.on_review(len(self.review_prompts))
        (case_id,) = [name for name in self.reviews if f"Change {name}" in prompt]
        self.reviewed.append(case_id)
        return _give(self.reviews[case_id])

    def _match(self, messages) -> object:
        prompt = messages[-1].content
        self.match_prompts.append(prompt)
        comment = prompt.split("## Review comment\n\n")[1].split("\n\n## Correction")[0]
        answer = _give(self.matches.get(comment))
        if isinstance(answer, dict):
            return answer
        return {"reason": "Compared.", "bug_id": answer}


def _give(answer: object) -> object:
    if isinstance(answer, BaseException):
        raise answer
    return answer


@pytest.fixture
def models(tmp_path, monkeypatch) -> StandIns:
    """Register the stand-ins as provider "local", for the command line too."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    stand_ins = StandIns()
    monkeypatch.setitem(
        reviewer_config._BUILTIN_PROVIDERS,
        "local",
        ProviderDefinition(
            lambda _config, _credential: stand_ins,
            requires_credential=False,
            default_api_key_env=None,
        ),
    )
    return stand_ins

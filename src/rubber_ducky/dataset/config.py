"""The ``dataset`` settings: whether finished reviews are collected, and how."""

import json
import os
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from rubber_ducky.core.reviewer_config import reviewer_config_path

_CAPTURE_VARIABLE = "RUBBER_DUCKY_DATASET_CAPTURE"
_PATH_VARIABLE = "RUBBER_DUCKY_DATASET_PATH"


class Capture(StrEnum):
    OFF = "off"
    ISSUES_ONLY = "issues_only"
    ALL = "all"


class Payload(StrEnum):
    """What to keep of the reviewed diffs and plans."""

    FULL = "full"
    HASH = "hash"


class DatasetConfigurationError(ValueError):
    """Raised when the dataset settings cannot be used."""


class PrivacyConfig(BaseModel):
    """What is taken out of an entry before it is written."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=False)

    scrub: bool = True
    payload: Payload = Payload.FULL


class DatasetConfig(PrivacyConfig):
    """Where and when finished reviews are collected."""

    capture: Capture = Capture.OFF
    corpus_path: Path

    @field_validator("corpus_path")
    @classmethod
    def path_is_absolute(cls, value: Path) -> Path:
        # One corpus serves every project, so it can't depend on the folder.
        try:
            expanded = value.expanduser()
        except RuntimeError as error:  # "~name" of an account that doesn't exist.
            raise ValueError(f"corpus_path: {error}") from error
        if not expanded.is_absolute():
            raise ValueError("corpus_path must be absolute or start with ~")
        return expanded


def default_corpus_path(
    environment: Mapping[str, str],
    home_directory: Path | None = None,
) -> Path:
    data_home = Path(environment.get("XDG_DATA_HOME") or "")
    if not data_home.is_absolute():
        data_home = (home_directory or Path.home()) / ".local" / "share"
    return data_home / "rubber_ducky" / "dataset" / "corpus.jsonl"


def load_dataset_config(
    *,
    config_path: Path | None = None,
    environment: Mapping[str, str] | None = None,
    home_directory: Path | None = None,
) -> DatasetConfig:
    """Load environment, then global settings. Nothing is collected by default."""

    env = os.environ if environment is None else environment
    values = _file_values(
        config_path
        or reviewer_config_path(environment=env, home_directory=home_directory)
    )
    for variable, name in (
        (_CAPTURE_VARIABLE, "capture"),
        (_PATH_VARIABLE, "corpus_path"),
    ):
        if env.get(variable):
            values[name] = env[variable]
    values.setdefault("corpus_path", default_corpus_path(env, home_directory))
    try:
        return DatasetConfig.model_validate(values)
    except ValidationError as error:
        raise DatasetConfigurationError(f"dataset settings: {error}") from error


def _file_values(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise DatasetConfigurationError(f"cannot read {path}: {error}") from error
    values = settings.get("dataset", {}) if isinstance(settings, dict) else None
    if not isinstance(values, dict):
        raise DatasetConfigurationError(f"dataset in {path} must be an object")
    return dict(values)

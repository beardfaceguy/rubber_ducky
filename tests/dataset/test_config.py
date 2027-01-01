import json
from pathlib import Path

import pytest

from rubber_ducky.dataset.config import (
    Capture,
    DatasetConfigurationError,
    Payload,
    load_dataset_config,
)


def load(tmp_path: Path, dataset: object = None, **environment: str):
    path = tmp_path / "config.json"
    if dataset is not None:
        path.write_text(json.dumps({"reviewer": {}, "dataset": dataset}))
    return load_dataset_config(
        config_path=path, environment=environment, home_directory=tmp_path
    )


@pytest.mark.parametrize("dataset", [None, {}])
def test_nothing_is_collected_by_default(tmp_path: Path, dataset) -> None:
    config = load(tmp_path, dataset)

    assert config.capture is Capture.OFF
    assert config.scrub is True
    assert config.payload is Payload.FULL
    assert config.corpus_path == (
        tmp_path / ".local/share/rubber_ducky/dataset/corpus.jsonl"
    )


def test_settings_are_read_from_the_global_file(tmp_path: Path) -> None:
    config = load(
        tmp_path,
        {
            "capture": "issues_only",
            "corpus_path": "/data/c.jsonl",
            "scrub": False,
            "payload": "hash",
        },
    )

    assert config.capture is Capture.ISSUES_ONLY
    assert config.corpus_path == Path("/data/c.jsonl")
    assert (config.scrub, config.payload) == (False, Payload.HASH)


def test_the_environment_comes_before_the_file(tmp_path: Path) -> None:
    config = load(
        tmp_path,
        {"capture": "all", "corpus_path": "/data/c.jsonl"},
        RUBBER_DUCKY_DATASET_CAPTURE="off",
        RUBBER_DUCKY_DATASET_PATH="/other/c.jsonl",
    )

    assert config.capture is Capture.OFF
    assert config.corpus_path == Path("/other/c.jsonl")


@pytest.mark.parametrize(
    "dataset",
    [
        {"capture": "some"},
        {"captured": "all"},
        {"corpus_path": "relative.jsonl"},
        {"payload": "half"},
        ["all"],
    ],
)
def test_wrong_settings_are_refused(tmp_path: Path, dataset) -> None:
    with pytest.raises(DatasetConfigurationError):
        load(tmp_path, dataset)

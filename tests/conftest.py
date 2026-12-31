"""Settings for every test."""

import pytest


@pytest.fixture(autouse=True)
def no_real_dataset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep test reviews out of the dataset of the person running the tests."""

    monkeypatch.setenv("RUBBER_DUCKY_DATASET_CAPTURE", "off")

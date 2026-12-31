"""The file that finished reviews are collected in: one JSON object per line."""

import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

LOCK_TIMEOUT_SECONDS = 5.0


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold the corpus for one writer; other projects may use the same file."""

    if fcntl is None:
        raise OSError("collecting reviews needs file locks, which this system lacks")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = path.with_name(f"{path.name}.lock")
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        _lock(descriptor, path)
        yield
    finally:
        os.close(descriptor)


def _lock(descriptor: int, path: Path) -> None:
    """Wait for the lock, but not for long: the caller has a review to return."""

    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{path} is in use by another process") from None
        time.sleep(0.02)


def put(path: Path, entry: dict[str, Any]) -> None:
    """Add an entry, or replace the one with its ID. Hold ``locked`` meanwhile.

    The file is written anew and then swapped in, so a crash can't damage it.
    """

    line = encode(entry)
    needle = json.dumps(entry["id"]).encode()
    replaced = False
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            for old in _lines(path):
                stored = _entry(old) if needle in old else None
                if stored is None or stored.get("id") != entry["id"]:
                    output.write(old)
                    continue
                if _same(stored, entry):
                    return
                output.write(line)
                replaced = True
            if not replaced:
                output.write(line)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def encode(entry: dict[str, Any]) -> bytes:
    return (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")


def _lines(path: Path) -> Iterator[bytes]:
    if not path.exists():
        return
    with path.open("rb") as corpus:
        for line in corpus:
            yield line if line.endswith(b"\n") else line + b"\n"


def _entry(line: bytes) -> dict[str, Any] | None:
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def _same(stored: dict[str, Any], entry: dict[str, Any]) -> bool:
    """Compare what was reviewed, not when and by what version it was written."""

    return {**stored, "provenance": None} == {**entry, "provenance": None}

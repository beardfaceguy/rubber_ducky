"""Locks on open files, which end with the process that holds them."""

import time

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

LOCK_TIMEOUT_SECONDS = 5.0


def available() -> bool:
    return fcntl is not None


def acquire(descriptor: int, name: object) -> None:
    """Wait for the lock, but not for long: the caller has a review to return.

    Closing ``descriptor`` ends the lock.
    """

    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{name} is in use by another process") from None
        time.sleep(0.02)


def acquire_if_possible(descriptor: int, name: object) -> None:
    """Like ``acquire``, but go on where the system or the disk has no locks."""

    if not available():
        return
    try:
        acquire(descriptor, name)
    except TimeoutError:
        raise
    except OSError:
        pass

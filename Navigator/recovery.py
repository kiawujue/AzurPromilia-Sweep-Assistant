"""Recovery outcomes and a per-worker clock that excludes confirmed network waits."""

import time as _time
from contextvars import ContextVar

DEFERRED_SWEEP = 13


class DeferredStep(RuntimeError):
    """A known, uncompleted operation. Only resume a schedule after a confirmed pause."""


class MapPositionError(DeferredStep):
    """Map positioning failed before a transfer was sent."""


class DataTimeout(DeferredStep):
    """Fresh game frames arrived without the expected optional data."""


class _ActiveClock:
    _excluded = ContextVar("excluded_network_seconds", default=0.)

    def monotonic(self):
        return _time.monotonic() - self._excluded.get()

    def exclude(self, duration):
        self._excluded.set(self._excluded.get() + max(0., duration))

    def __getattr__(self, name):
        return getattr(_time, name)


clock = _ActiveClock()


def wait_data(driver, predicate, timeout, message, log, **options):
    """Only retry a specific readiness timeout, never cancellation or loss of focus."""
    try:
        return driver.wait(predicate, timeout=timeout, msg=message,
                           timeout_error=DataTimeout, **options)
    except DataTimeout:
        driver.release_inputs()
        log(f"{message} · 松键后重新读取一次")
        return driver.wait(predicate, timeout=timeout, msg=message,
                           timeout_error=DataTimeout, **options)

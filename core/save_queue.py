"""One background writer per save target, so saves run one at a time and in order.

Before this, every save started its own thread. Two saves close together could finish
in either order, so an older copy of the data could overwrite a newer one in Mongo.

A CoalescingWriter keeps one daemon thread. `request()` marks a save as wanted and
returns at once. While a save is running, any number of further requests collapse into
a single follow-up save, which writes the newest data. When a save fails it is retried
a few times, unless a newer request is already waiting (that one carries newer data).
`flush()` waits until nothing is pending, for use at shutdown.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("cricverse.saves")
_UNSET = object()


class CoalescingWriter:
    def __init__(self, name: str, fn, *, retries: int = 2, retry_delay: float = 3.0):
        self.name = name
        self.fn = fn
        self.retries = retries
        self.retry_delay = retry_delay
        self.runs = 0           # calls of fn, successful or not
        self.failures = 0       # saves given up after every retry
        self._cond = threading.Condition()
        self._pending = False
        self._arg = _UNSET
        self._busy = False
        self._thread = None

    def request(self, arg=_UNSET) -> None:
        """Ask for a save. With an argument, the newest argument is the one saved."""
        with self._cond:
            self._pending = True
            self._arg = arg
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name=f"save-{self.name}", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._pending:
                    self._cond.wait()
                arg, self._arg = self._arg, _UNSET
                self._pending = False
                self._busy = True
            try:
                self._run(arg)
            except BaseException:  # never let the writer thread die
                log.exception("%s writer crashed", self.name)
            finally:
                with self._cond:
                    self._busy = False
                    self._cond.notify_all()

    def _run(self, arg) -> None:
        for attempt in range(self.retries + 1):
            try:
                result = self.fn() if arg is _UNSET else self.fn(arg)
            except Exception:
                log.exception("%s save raised", self.name)
                result = False
            self.runs += 1
            if result is not False:     # True, or None when there is no database
                return
            with self._cond:
                if attempt < self.retries:
                    self._cond.wait_for(lambda: self._pending, timeout=self.retry_delay)
                if self._pending:       # a newer save is queued and carries newer data
                    return
        self.failures += 1
        log.error("%s save failed %d times; the next change will try again",
                  self.name, self.retries + 1)

    def flush(self, timeout: float | None = None) -> bool:
        """Wait until no save is pending or running. False if the timeout ran out."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while self._pending or self._busy:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._cond.wait(remaining)
        return True

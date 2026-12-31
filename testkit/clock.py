"""A clock that only the test moves."""

from threading import Lock

from omnigate.service import moments

START = "2026-01-05T10:00:00Z"


class TestClock:
    __test__ = False

    def __init__(self, at=START):
        self.at = at
        self.lock = Lock()

    def now(self):
        with self.lock:
            return self.at

    def exact(self):
        return self.now()[:-1] + ".000Z"

    def pass_(self, seconds=0, days=0):
        with self.lock:
            self.at = moments.later(self.at, seconds, days)
        return self.at

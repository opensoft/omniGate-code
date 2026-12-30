"""Stop the service at one exact point, and start it again from its records alone.

The points are the places where a real program can end between two effects: before a change
is final, after it and before the mark moves, after the mark and before the answer leaves,
before a call to another part and after it.
"""

from contextlib import contextmanager

from omnigate.service.ports import Part


class Stopped(BaseException):
    """The program has ended here. Nothing in the service may catch this."""


class Points:
    """Counts every point that a run passes, and stops the service at one of them."""

    def __init__(self, stop_at=None):
        self.stop_at = stop_at
        self.passed = []

    def reach(self, name):
        """`stop_at` is the number of a point, or a name: then the first point with it."""
        self.passed.append(name)
        if self.stop_at in (len(self.passed), name) and not (name == self.stop_at and self.passed.count(name) > 1):
            raise Stopped(name)

    @contextmanager
    def watch(self, service):
        store = service.store
        committed, change, ask = store.committed, store.change, Part.ask
        points = self

        @contextmanager
        def watched():
            with change() as tx:
                yield tx
                points.reach("before the change is final")

        def after(run):
            points.reach("after the change, before the mark")
            committed(run)
            points.reach("after the mark, before the answer")

        def call(part, name, body=None):
            effect = name in ("claim", "record", "sign_out", "report_end", "check", "use", "launch")
            if effect:
                points.reach(f"before the call {name}")
            said = ask(part, name, body)
            if effect:
                points.reach(f"after the call {name}")
            return said

        store.committed, store.change, Part.ask = after, watched, call
        try:
            yield self
        finally:
            store.committed, store.change, Part.ask = committed, change, ask

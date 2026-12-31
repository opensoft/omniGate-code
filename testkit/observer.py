"""Counts from outside what the service cannot influence.

It stands on the wire between the service and the machines, and inside each machine. An
answer that is lost on its way still counts as a release of input.
"""

from collections import Counter
from threading import Lock


class Observer:
    def __init__(self):
        self.lock = Lock()
        self.starts = Counter()     # by job
        self.started = []           # every start with its attempt, machine and worker copy
        self.releases = Counter()   # by permit: every answer that held input
        self.released = {}          # by permit: each different one-time value and input
        self.forbidden = Counter()  # what a machine tried and the service refused
        self.away = 0               # calls of somebody whom the service does not know
        self.unanswered = 0         # calls that reached the service, while its answer never came as far as the wire
        self.running = set()
        self.most = 0

    def answer(self, operation, body, status, said):
        """One answer of the service, before anything can lose it."""
        with self.lock:
            if status == 403 and "do" not in said and "proof" not in said:
                self.away += 1
            if operation == "redeem":
                permit = ((body.get("permit") or {}).get("body") or {}).get("permit")
                if status == 200 and "inputs" in said:
                    self.releases[permit] += 1
                    self.released.setdefault(permit, set()).add(body.get("nonce"))
                elif status != 200:
                    self.forbidden[said.get("reason")] += 1

    def silent(self):
        """What the service did with this call is not known here, so the count of releases may be too low."""
        with self.lock:
            self.unanswered += 1

    def start(self, job, number, machine, worker, copy):
        with self.lock:
            self.starts[job] += 1
            self.started.append((job, number, machine, worker, copy))
            self.running.add((job, number))
            self.most = max(self.most, len(self.running))

    def only_starts(self):
        """For a machine whose answers are already counted on the wire."""
        seen = Observer()
        seen.start, seen.end = self.start, self.end
        return seen

    def end(self, job, number):
        with self.lock:
            self.running.discard((job, number))

    def counts(self):
        with self.lock:
            return {
                "starts": sum(self.starts.values()),
                "most_starts_of_one_job": max(self.starts.values(), default=0),
                "permits_that_released_input": len(self.releases),
                "answers_with_input": sum(self.releases.values()),
                "most_values_for_one_permit": max(map(len, self.released.values()), default=0),
                "most_running_at_once": self.most,
                "calls_of_strangers": self.away,
                "calls_without_an_answer": self.unanswered,
                "refused": dict(sorted(self.forbidden.items())),
            }

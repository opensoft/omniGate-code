"""`python -m testkit --once` takes one made-up job through a real service program."""

import argparse
import json
import sys

from .database import Server
from .outside import Outside


def once(server, plan=None):
    """One job from the request to its recorded result. Returns what was seen from outside."""
    with Outside(server, plan) as w:
        made = w.request(text="omniGate")
        w.parts.domain.approve = True
        status, said = w.submit(made)
        job = made["envelope"]["job_id"]
        if status != 200:
            return {"passed": False, "answer": said}
        w.until(lambda: w.attempts(job))
        machine = w.holder(job)
        entry = w.until(lambda: machine.take(job))
        said = w.until(lambda: next((a for a in [machine.redeem(entry)] if a["do"] != "ask again"), None))
        machine.start(entry)
        machine.report_start(entry)
        machine.work(entry)
        machine.report_result(entry)
        machine.report_end(entry)
        w.until(lambda: w.status(job)["outcome"]["use_approved"] is not None)
        w.until(lambda: w.rows("SELECT 1 AS free FROM taken WHERE freed IS NOT NULL"))
        choices = w.rows("SELECT accepted FROM choices")
        counts, outcome = w.observer.counts(), w.status(job)["outcome"]
        passed = (
            counts["starts"] == 1 and counts["answers_with_input"] == 1 and choices == [{"accepted": True}]
            and outcome == {"verified": True, "exit": 0, "recorded": True, "use_approved": True}
        )
        return {"passed": passed, "counts": counts, "accepted_choices": len(choices), "outcome": outcome}


def main():
    parser = argparse.ArgumentParser(prog="python -m testkit", description=__doc__)
    parser.add_argument("--once", action="store_true", required=True, help="run one made-up job and stop")
    parser.parse_args()
    with Server() as server:
        seen = once(server)
    print(json.dumps(seen, indent=2))
    return 0 if seen["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

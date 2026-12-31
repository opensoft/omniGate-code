"""Test omniGate alone.

`python -m testkit --once` takes one made-up job through a real service program.
`python -m testkit --all` runs every test, in several processes, and writes one result file.
`python -m testkit --serve ADDRESS:PORT --folder FOLDER` serves one machine from outside. It takes one
order in each line, and `help` lists them.
"""

import argparse
import json
import sys
from pathlib import Path

from . import ending, run, serve
from .database import Server
from .outside import Outside


def once(server, plan=None):
    """One job from the request to its recorded result. Returns what was seen from outside."""
    with ending.until_the_end(lambda: Outside(server, plan)) as w:
        made = w.request(text="omniGate")
        w.parts.domain.approve = True
        status, said = w.submit(made)
        job = made["envelope"]["job_id"]
        if status != 200:
            return {"passed": False, "answer": said}
        w.until(lambda: w.attempts(job))
        machine = w.holder(job)
        entry = w.until(lambda: machine.take(job))
        w.until(lambda: next((a for a in [machine.redeem(entry)] if a["do"] != "ask again"), None))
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


def whole(given):
    result = run.everything(given.parts)
    if given.result:
        Path(given.result).write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "checks"}, indent=1))
    return 0 if result["status"] == "passed" else 1


def main():
    parser = argparse.ArgumentParser(prog="python -m testkit", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--once", action="store_true", help="run one made-up job and stop")
    what.add_argument("--all", action="store_true", help="run every test")
    what.add_argument("--serve", metavar="ADDRESS:PORT", help="serve one machine from outside, on this address only")
    parser.add_argument("--folder", help="where --serve writes the set-up file and the command file")
    parser.add_argument("--command", metavar="FILE", help="the command file for --serve")
    parser.add_argument("--limit", metavar="NAME=NUMBER", action="append", help="a limit of the service for --serve")
    parser.add_argument("--result", metavar="FILE", help="where to write the result")
    parser.add_argument("--parts", type=int, help="how many processes share the tests")
    given = parser.parse_args()
    if given.all:
        return whole(given)
    ending.listen()
    if given.serve:
        if not given.folder:
            parser.error("--serve needs --folder")
        with Server() as server:
            serve.run(server, given)
        return 0
    with Server() as server:
        seen = once(server)
    print(json.dumps(seen, indent=2))
    return 0 if seen["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

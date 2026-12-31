"""Keep the service and its stand-ins running for one combination test with a machine from outside.

`python -m testkit --serve ADDRESS:PORT --folder FOLDER` writes the set-up file and the command file
into the folder, and then takes one order in each line. `help` lists them. At the end, the service,
its records, its keys and these files are gone. Only the result file stays.
"""

import json
import sys
import time
from pathlib import Path

from omnigate.service import canonical
from omnigate.service.api import Quiet, application
from omnigate.service.app import Running

from . import ending
from .relay import STEPS, Relay
from .run import commit
from .within import Whole, Within
from .world import Combination

FILE = "turn-text.json"
NOT_ON_THE_WIRE = ("starts", "most_starts_of_one_job", "most_running_at_once")
EXAMPLE = {
    "version": "provisional.omnigate.command.1", "image": canonical.digest("no image: a made-up machine needs none"),
    "run": ["turn-the-input-around"], "inputs": ["text"], "output": "output.txt",
}
# The drafts that this version follows, at the revisions that the ratified change was compared with.
FOLLOWED = [
    {"rules": "shared Foundry rules", "draft": "https://github.com/opensoft/openXfactory/pull/1404", "revision": "6161a530b5ab395c17177df27917428bcef563b3"},
    {"rules": "working rules", "draft": "https://github.com/opensoft/openXfoundry-spec/pull/2", "revision": "c7d0ef79c0218437f54dd9cdd62245f7c1ccb799"},
]
PLAN = {"machines": {"m1": {"kind": "linux", "slots": 1, "rings": ["alpha"], "copies": [("writer", 1), ("writer", 2)]}}}


class Served(Combination):
    """The made-up factory around one machine that is somewhere else."""

    def __init__(self, server, address, folder, command=None, limits=None):
        self.out, self.given, self.job_now = Path(folder), command or EXAMPLE, None
        self.wire = self.running = None
        self.address = address
        super().__init__(server, PLAN | {"command": canonical.digest(self.given), "limits": limits or {}})

    def build(self, *given):
        super().build(*given)
        self.wire.actions = {"stop": lambda: self.stop(self.job_now), "withdraw": self.withdraw}
        self.write()

    # Only the wire has an address. Everything else waits behind a file in the private folder.

    def place(self):
        return self.folder / "parts"

    def connect(self, host, port, timeout):
        return Within(self.place(), timeout)

    # The wire has to be there before the set-up file can name it, and the service comes last.

    def setup(self, name, row):
        if self.wire is None:
            self.wire = Relay(*self.address, self.observer)
            self.ends.callback(self.wire.close)
        made = super().setup(name, row)
        return made | {"service": {"url": self.wire.url, "key": None}, "commands": [{"command": self.command_digest, "file": FILE}]}

    def start(self, **changes):
        super().start(**changes)
        file = self.folder / "service"
        listening = Whole(str(file), Quiet)
        listening.set_app(application(self.service))
        self.running = Running(self.service, listening)
        self.wire.target = file
        return self.service

    def halt(self):
        self.wire.target = None
        running, self.running = self.running, None
        running.stop() if running else super().halt()

    def health(self):
        """Only the machine from outside reports itself."""

    def work(self, passes=1):
        """The service works by itself. This only gives it the time for some passes."""
        time.sleep(0.12 * passes)

    def write(self):
        self.out.mkdir(parents=True, exist_ok=True)
        (self.setup_file, self.command_file) = files = self.out / "machine.json", self.out / FILE
        for file, value in zip(files, (self.machines["m1"].setup, self.given)):
            file.unlink(missing_ok=True)        # one from before could be open to others
            self.ends.callback(file.unlink, missing_ok=True)
            file.touch(mode=0o600, exist_ok=False)
            file.write_bytes(canonical.write(value))

    def withdraw(self):
        self.parts.approval.jobs[self.job_now]["current"] = False

    # The orders of the tester. Each gets one line back.

    def order(self, line):
        words = line.split()
        if not words:
            return None
        does = getattr(self, "do_" + words[0], None)
        if does is None:
            return {"error": f"no such order: {words[0]}. Try help."}
        try:
            return does(*words[1:])
        except (TypeError, ValueError, KeyError, AssertionError) as fault:
            return {"error": f"{type(fault).__name__}: {fault}"}

    def do_help(self):
        """This list."""
        orders = {name[3:]: getattr(self, name).__doc__ for name in sorted(dir(self)) if name.startswith("do_")}
        return {"orders": orders, "steps": STEPS}

    def do_job(self, *text):
        """job [TEXT]: submit one approved job with this made-up input."""
        made = self.request(text=" ".join(text) or "omniGate")
        status, said = self.submit(made)
        if status == 200:
            self.job_now = made["envelope"]["job_id"]
        return {"status": status, **said}

    def do_again(self):
        """again: approve the job anew, after a decision that it may run again."""
        self.approve(self.requests[self.job_now])
        made = self.requests[self.job_now] | {"operation": f"op-again-{len(self.rows('SELECT 1 FROM receipts'))}"}
        return self.submit(made, approve=False)[1]

    def do_at(self, when, *words):
        """at before|after STEP lose|cut|stop|withdraw|wait SECONDS: do this once, at the next such step."""
        cut = len(words) - (2 if words[-2:-1] == ("wait",) else 1)
        self.wire.at(when, " ".join(words[:cut]), " ".join(words[cut:]))
        return {"waiting": self.wire.waiting}

    def do_cut(self):
        """cut: end contact with the machine."""
        self.wire.connected = False
        return {"connected": False}

    def do_mend(self):
        """mend: let the machine make contact again."""
        self.wire.connected = True
        return {"connected": True}

    def do_stop(self):
        """stop: ask for a stop of the job."""
        return self.stop(self.job_now)[1]

    def do_withdraw(self):
        """withdraw: end the approval of the job."""
        self.withdraw()
        return {"withdrawn": self.job_now}

    def do_status(self):
        """status: what a caller sees of the job."""
        return self.status(self.job_now)

    def do_show(self):
        """show: what the person who decides sees of the job."""
        return self.decide("show", job=self.job_now)[1]

    def do_look(self):
        """look: what an operator sees."""
        return self.operator("look")[1]

    def do_counts(self):
        """counts: what the observer on the wire has counted. Starts are not here: only the machine shows them."""
        seen = {name: value for name, value in self.observer.counts().items() if name not in NOT_ON_THE_WIRE}
        return seen | {"steps": dict(sorted(self.wire.steps.items())), "waiting": self.wire.waiting}

    def do_decide(self, again, *reason):
        """decide yes|no [REASON]: settle the held attempt. With yes, the job may run again."""
        if again not in ("yes", "no"):
            raise ValueError("yes or no")
        number = self.attempts(self.job_now)[-1]["number"]
        return self.decide("attempt", job=self.job_now, number=number, again=again == "yes", reason=" ".join(reason) or "a test")[1]

    def do_freeze(self):
        """freeze: an operator freezes launches."""
        return self.operator("freeze")[1]

    def do_unfreeze(self):
        """unfreeze: an operator allows launches again."""
        return self.operator("unfreeze")[1]

    def do_restart(self):
        """restart: stop the service without a goodbye and start it again."""
        self.restart()
        return {"restarted": True}

    def do_backup(self):
        """backup: copy the database of the service."""
        self.saved = self.backup()
        return {"saved": True}

    def do_restore(self):
        """restore: put that copy in place of the database."""
        self.restore(self.saved)
        return {"restored": True}

    def do_confirm(self):
        """confirm: after a restore, an operator confirms that everything is accounted for."""
        return self.operator("confirm", machines={name: "in service" for name in self.machines})[1]


def run(server, given, orders=sys.stdin, say=print):
    """Serve one test until the orders end. Returns what was counted."""
    host, _, port = given.serve.rpartition(":")
    command = json.loads(Path(given.command).read_text()) if given.command else None
    limits = {name: int(value) for name, _, value in (one.partition("=") for one in given.limit or [])}
    with ending.until_the_end(lambda: Served(server, (host, int(port)), given.folder, command, limits)) as w:
        say(json.dumps({
            "listens": w.wire.url, "set-up file": str(w.setup_file), "command file": str(w.command_file), "run": w.issuer.run,
            # What remains if this program is killed without a chance to clean up.
            "folders": [str(w.folder), str(server.root)], "postgresql": server.program,
        }), flush=True)
        for line in orders:
            if line.strip() == "end":
                break
            said = w.order(line)
            if said is not None:
                say(json.dumps(said, default=str), flush=True)
        jobs = {job: w.status(job) for job in w.requests}
        events = [{k: e[k] for k in ("id", "at", "kind", "who", "job", "number", "machine", "body")} for e in w.rows("SELECT * FROM events ORDER BY id")]
        seen = {"mode": w.mode, "run": w.issuer.run, "source_rules": FOLLOWED, "source": commit(), "counts": w.do_counts(), "jobs": jobs, "events": events}
        if given.result:
            Path(given.result).write_text(json.dumps(seen, indent=1, default=str) + "\n")
        say(json.dumps({"ended": True, "counts": seen["counts"]}), flush=True)
    return seen

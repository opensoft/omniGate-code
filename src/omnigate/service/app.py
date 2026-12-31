"""One service: its settings, its records, the other parts and the work between requests."""

import logging
from http.client import HTTPConnection
from threading import Event, Thread

import psycopg

from . import admission, choice, closing, moments, placement, recovery, results, start
from .api import server
from .identity import Checker, sign
from .ports import Approval, Clock, Domain, Enrollment, Evidence, Factory, Launcher, Refused, Rings, Silent, Stranger
from .records.mark import Journals, Mark
from .records.store import Restored, Store
from .settings import offered, real_clock

log = logging.getLogger(__name__)
PARTS = {
    "approval": Approval, "factory": Factory, "enrollment": Enrollment,
    "evidence": Evidence, "domain": Domain, "rings": Rings,
}
HANDLERS = {
    ("approval", "approval"): recovery.learned,
    ("approval", "claim"): admission.claimed,
    ("approval", "record"): results.recorded,
    ("factory", "sign_out"): choice.signed_out,
    ("factory", "report_end"): results.reported,
    ("domain", "check"): results.checked,
    ("domain", "use"): results.used,
}


class Service:
    """Starts completely or not at all. `NotStarted` names the setting that is wrong."""

    name = "omnigate"

    def __init__(self, settings, clock=None, connect=HTTPConnection):
        """`connect` opens a connection to a part. A test may reach its stand-ins without an address."""
        # Checked here too, because a program may start the service without the settings file.
        offered(settings.mode)
        real_clock(settings.mode, "clock" not in settings.parts and (clock is None or isinstance(clock, moments.System)))
        self.settings = settings
        self.checker = Checker(settings.run, settings.issuer)
        wait = settings.limits["answer_milliseconds"] / 1000
        self.parts = {name: kind(settings.parts[name], self.checker, wait, connect) for name, kind in PARTS.items()}
        for name, part in self.parts.items():
            setattr(self, name, part)
        self.launchers = {
            kind: Launcher({"url": row["url"], "name": row["name"]}, self.checker, wait, connect)
            for kind, row in settings.launchers.items() if "url" in row
        }
        named = [(f"parts.{name}", part) for name, part in self.parts.items()]
        named += [(f"launchers.{kind}", part) for kind, part in self.launchers.items()]
        if "clock" in settings.parts:
            asked = Clock(settings.parts["clock"], self.checker, wait, connect)
            named.append(("parts.clock", asked))
            clock = clock or asked
        self.clock = clock or moments.System()
        self.callers = set()    # the machines whose first call is recorded, for each recovery
        self.behind = {}    # calls without a usable answer, and when each was tried last
        start.identities(named)
        self.mark = Mark(settings.state)
        self.journals = Journals(settings.state)
        self.store = Store(settings.database, self.mark, self.clock)
        try:
            start.database(settings, self.store, self.mark, self.journals)
            self.key = self.mark.key()
            self.public = self.key.public_key().public_bytes_raw()
            self.notice()
            self.enroll()
        except BaseException:
            self.store.close()
            raise

    def close(self):
        self.store.close()

    def sign(self, body):
        return {"body": body, "signature": sign(self.key, body)}

    def notice(self):
        """Freeze when the database is not the one that the mark belongs to."""
        with self.store.one:
            why = start.restored(self.store, self.mark)
            if why:
                log.warning("recovery: %s", why)
                try:
                    start.recover(self.store, self.mark, self.clock, why)
                except start.Foreign:
                    log.error("the database belongs to another test run, so nothing goes on")
                else:
                    self.enroll()

    def recover(self, why):
        number = start.recover(self.store, self.mark, self.clock, why)
        self.enroll()
        return number

    def enroll(self):
        """A row for each machine in the settings. A machine that left them keeps its row."""
        with self.store.pinned(), self.store.read() as rows:
            known = {m["machine"] for m in rows.all("SELECT machine FROM machines")}
        new = [name for name in self.settings.machines if name not in known]
        if new:
            with self.store.pinned(), self.store.change() as tx:
                for name in new:
                    tx.add("machines", machine=name)
                    tx.event("machine added", machine=name)

    def confirm(self, tx, message, answer):
        tx.set("messages", {"id": message["id"]}, confirmed=tx.at, answer=answer)
        return True

    def send(self):
        """Repeat every stored call until its part has confirmed it."""
        with self.store.read() as rows:
            waiting = rows.all("SELECT * FROM messages WHERE confirmed IS NULL ORDER BY id")
            recovering = rows.run["recovering"]
        # A call that failed goes behind the others, or it would keep them all from this part.
        waiting.sort(key=lambda message: (self.behind.get(message["id"], 0), message["id"]))
        silent = set()
        for message in waiting:
            part, call = message["part"], message["call"]
            if part in silent or (recovering and part == "domain"):
                continue
            try:
                said = self.parts[part].ask(call, message["body"] | {"key": message["key"]})
            except (Silent, Stranger) as fault:
                log.info("%s", fault)
                silent.add(part)
                self.behind[message["id"]] = max(self.behind.values(), default=0) + 1
                continue
            except Refused as fault:
                # It settles nothing, whatever the reason is, so the call is repeated.
                log.info("%s refused %s: %s", part, call, fault)
                continue
            self.behind.pop(message["id"], None)
            HANDLERS[part, call](self, message, said)

    def work(self):
        """One pass over everything that waits. It relies on the records alone."""
        for step in STEPS:
            self.take(step)

    def take(self, step):
        try:
            with self.store.pinned():
                step(self)
        except Restored:
            self.notice()
        except (psycopg.Error, Silent, Stranger) as fault:
            log.warning("%s stopped early: %s", step.__name__, fault)


STEPS = (Service.send, recovery.compare, closing.timers, placement.place, placement.launch, placement.observe)


class Running:
    """The service with its HTTP server and its worker, until `stop`."""

    def __init__(self, service, listening=None):
        """`listening` is a server for this service that a test has made. The settings name the usual one."""
        self.service = service
        self.server = listening or server(service, service.settings.listen["host"], service.settings.listen["port"])
        self.port = self.server.server_port
        self.ending = Event()
        self.threads = [
            Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True),
            Thread(target=self.work, daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    def work(self):
        while not self.ending.is_set():
            for step in STEPS:
                try:
                    self.service.take(step)
                except Exception:
                    # A fault in one step must not end the others, or every later pass.
                    log.exception("%s failed", step.__name__)
            self.ending.wait(self.service.settings.pass_seconds)

    def stop(self):
        self.ending.set()
        self.server.shutdown()
        self.server.server_close()
        for thread in self.threads:
            thread.join(10)
        self.service.close()

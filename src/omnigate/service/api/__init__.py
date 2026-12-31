"""The four ways in. Each checks who is calling before it reads what they send."""

import logging
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import psycopg

from .. import admission, callers, canonical, choice, contact, journals, operate, recovery, results, settle
from ..answers import Again, Answer, Forbid, Unknown, Unusable
from ..formats import problem
from ..identity import Stranger
from ..ports import Refused, Silent
from ..records.store import Restored

log = logging.getLogger(__name__)
MOST = 4 * 1024 * 1024
JOURNAL = 64 * 1024 * 1024      # a machine may have a long history
STATUS = {200: "OK", 403: "Forbidden", 409: "Conflict", 422: "Unprocessable Content", 500: "Internal Server Error", 503: "Service Unavailable"}
WAYS = {
    "caller": {
        "submit": admission.submit, "status": callers.status, "stop": callers.stop, "evidence": callers.evidence,
        "receipt": callers.receipt, "capabilities": callers.capabilities,
    },
    "host": {
        "next": contact.next_launch, "permit": contact.permit, "redeem": choice.redeem, "return": choice.give_back,
        "started": results.started, "ended": results.ended, "result": results.deliver, "journal": contact.journal,
        "health": contact.health,
    },
    "operator": {
        "look": operate.look, "freeze": operate.freeze, "unfreeze": operate.unfreeze, "restored": operate.restored,
        "confirm": recovery.confirm, "allow": operate.allow, "out": operate.out, "back": operate.back,
    },
    "decision": {"show": settle.show, "attempt": settle.attempt, "go_on": settle.go_on, "level": settle.level},
}
# These only read, so nothing can have happened when they fail.
READS = {"status", "evidence", "receipt", "capabilities", "look", "show", "permit"}


def most(way, operation):
    """How many bytes one request may have."""
    return JOURNAL if (way, operation) == ("host", "journal") else MOST


def oversized(way, operation):
    return Unusable(f"send a POST with at most {most(way, operation) // 1024 // 1024} MiB")


def answer(svc, way, operation, token, raw):
    """One request. Returns the status and the answer, whatever happens."""
    status, body = answered(svc, way, operation, token, raw)
    return status, timed(svc, way, body)


def timed(svc, way, body):
    """A machine compares its own clock with the time at which the answer leaves."""
    if way != "host":
        return body
    try:
        return body | {"time": svc.clock.exact()}
    except (Silent, Stranger, Refused):
        return body


def answered(svc, way, operation, token, raw):
    said = None
    try:
        who = person(svc, way, token)
        with svc.store.pinned():
            said = read(svc, way, operation, who, raw)
            if way == "host":
                # Whatever ends the call here is the whole answer. It counts as no contact.
                marks, said = opened(said)
                journals.admit(svc, who["name"], operation, marks, said)
                who["mark"] = marks and marks["newest"]
            try:
                fits(way, operation, said)
                status, body = 200, WAYS[way][operation](svc, who, said)
            except Answer as fault:
                status, body = fault.status, fault.body
            return status, told(svc, way, operation, who, said, body)
    except Answer as fault:
        return fault.status, fault.body
    except (Silent, Stranger):
        # Only the clock is asked without a way to go on. Nothing was stored then.
        fault = Again("the service cannot tell the time now")
    except Restored:
        try:
            svc.notice()
        except psycopg.Error:
            log.exception("the database that was put in place cannot be read")
        fault = Unknown("the database was restored", **named(way, said))
    except psycopg.Error:
        log.exception("%s/%s: the database failed", way, operation)
        fault = Again("the records cannot be read now") if operation in READS else Unknown("the records failed", **named(way, said))
    except Exception:
        log.exception("%s/%s failed", way, operation)
        fault = Unknown("the service failed", **named(way, said))
    return fault.status, fault.body


def person(svc, way, token):
    """Who is asking. Nothing that they sent is read before."""
    try:
        who = svc.checker.token(token, way)
    except Stranger as fault:
        raise Forbid(str(fault)) from fault
    if way == "host" and who["name"] not in svc.settings.machines:
        raise Forbid("this machine is not in the settings")
    return who


def read(svc, way, operation, who, raw):
    if operation not in WAYS.get(way, {}):  # another part has a valid name too, and no way in
        raise Unusable("no such operation")
    try:
        said = canonical.read(raw or b"{}")
    except canonical.Malformed as fault:
        if way == "host":
            choice.note(svc, "unusable request", who["name"], None, None, operation=operation, why=str(fault))
        raise Unusable(f"the request is not usable JSON: {fault}") from fault
    return said


def opened(said):
    """The two journal marks and the call itself."""
    wrong = problem("host-call", said)
    if wrong:
        raise Unusable("the request has the wrong form", field=wrong[0])
    return said.get("marks"), said["call"]


def fits(way, operation, said):
    if operation != "submit":
        wrong = problem(way, {operation: said})
        if wrong:
            raise Unusable("the request has the wrong form", field=wrong[0])


def told(svc, way, operation, who, said, body):
    """At each contact, a machine also hears whether its work goes on."""
    if way != "host" or "attempts" in body:
        return body
    running = contact.reported(operation, said) if body["class"] == "accepted" else set()
    but = None
    try:
        if "do" in body:  # that is already the order for this attempt
            shown = said["permit"]["body"]
            but = (shown.get("job"), shown.get("attempt"))
        found = contact.standing(svc, who["name"], running, but)
    except Restored:
        raise
    except Exception:
        # The answer itself counts more. The next contact tells the rest.
        log.exception("%s: whether the work goes on is not known", who["name"])
        return body
    return body | {"attempts": found} if found else body


def named(way, said):
    """The job that a failed request was about, and where its state can be seen.

    A machine cannot look there. It repeats the same call, and that is safe for each of them.
    """
    if way == "host":
        return {}
    found = {"look": "status"}
    for part in (said, *(said.get(k) for k in ("envelope", "attempt") if isinstance(said, dict))):
        if isinstance(part, dict):
            job = part.get("job") or part.get("job_id")
            if isinstance(job, str):
                found["job"] = job
    return found


def application(svc):
    def app(environ, start):
        way, _, operation = environ.get("PATH_INFO", "/")[1:].partition("/")
        scheme, _, token = environ.get("HTTP_AUTHORIZATION", "").partition(" ")
        try:
            size = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            size = -1
        if environ["REQUEST_METHOD"] != "POST" or not 0 <= size <= most(way, operation):
            status, said = 422, timed(svc, way, oversized(way, operation).body)
        else:
            raw = environ["wsgi.input"].read(size)
            status, said = answer(svc, way, operation, token if scheme == "Bearer" else "", raw)
        body = canonical.write(said)
        start(f"{status} {STATUS[status]}", [("Content-Type", "application/json"), ("Content-Length", str(len(body)))])
        return [body]

    return app


class Threads(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    request_queue_size = 128


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def server(svc, host, port):
    return make_server(host, port, application(svc), Threads, Quiet)

"""The wire between a machine from outside and the service.

It listens only on the address that the test names, and it lets nothing through but the calls of a
machine. It counts every answer before anything can lose it. At a named step it can lose the answer,
cut contact, or do something in the made-up factory, such as withdrawing the approval.
"""

import json
import re
import socket
import time
from collections import Counter
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import RLock, Thread

from omnigate.service import canonical
from omnigate.service.api import most, oversized

from .within import Within

CALL = re.compile("/host/([a-z_]+)")
SIZE = re.compile("[0-9]{1,12}")
STEPS = {
    "health": "a health report", "about to start": "a health report that names an attempt as about to start",
    "next": "a request for work", "launch": "a launch is handed out", "permit": "a permit is fetched",
    "redeem": "a permit is shown", "input": "the input is released", "started": "a start is reported",
    "result": "a result is sent", "ended": "a proof is sent", "return": "a permit is returned", "journal": "the journal is sent",
}
ONLY_AFTER = ("launch", "input")    # only the answer shows these


def before(operation, call):
    return {operation, "about to start"} if operation == "health" and call.get("start") else {operation}


def after(operation, call, said):
    more = {"launch"} if said.get("launch") else {"input"} if "inputs" in said else set()
    return before(operation, call) | more


def one_address(host):
    """The address itself. `0` and an empty name are other words for every address of this computer."""
    try:
        found = socket.gethostbyname(host)
    except OSError as fault:
        raise ValueError(f"name the one address that the test machine can reach, and not {host}") from fault
    if found == "0.0.0.0":
        raise ValueError("name the one address that the test machine can reach")
    return found


class Relay:
    def __init__(self, host, port, observer):
        address = one_address(host)
        self.observer, self.lock = observer, RLock()
        self.target = None          # the socket file of the service, or None while it is down
        self.patience = 60          # seconds to wait for the service
        self.actions = {}           # what a test can do besides losing answers and cutting contact
        self.waiting = []           # (before or after, step, what to do), each used once
        self.done = []
        self.connected = True
        self.steps = Counter()      # how often each step was passed
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size, call = self.headers.get("Content-Length") or "0", CALL.fullmatch(self.path)
                fits = call and SIZE.fullmatch(size) and int(size) <= most("host", call[1])
                raw = self.rfile.read(int(size)) if fits else None
                answer = relay.carry(self.path, self.headers.get("Authorization") or "", raw)
                if answer is None:      # lost: the connection ends without a word
                    self.close_connection = True
                    return
                status, body = answer
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer((address, port), Handler)
        self.server.daemon_threads = True
        self.url = f"http://{host}:{self.server.server_port}"
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(10)

    # What a test asks for

    def at(self, when, step, what):
        """Do something once, at the next call that passes this step."""
        if when not in ("before", "after") or step not in STEPS or when == "before" and step in ONLY_AFTER:
            raise ValueError(f"no such step: {when} {step}")
        if what not in ("lose", "cut", *self.actions) and not what.startswith("wait "):
            raise ValueError(f"nobody can do this: {what}")
        with self.lock:
            self.waiting.append((when, step, what))

    def take(self, when, steps):
        with self.lock:
            now = [one for one in self.waiting if one[0] == when and one[1] in steps]
            self.waiting = [one for one in self.waiting if one not in now]
            self.done += now
        return [what for _, _, what in now]

    def act(self, when, steps):
        """Returns whether the call or its answer still arrives."""
        arrives = True
        for what in self.take(when, steps):
            if what == "cut":
                self.connected = False
            elif what.startswith("wait "):
                time.sleep(float(what.split()[1]))
            elif what != "lose":
                self.actions[what]()
            arrives = arrives and what not in ("lose", "cut")
        return arrives

    # One call

    def carry(self, path, proof, raw):
        """`raw` is None for a call that is larger than the service would read."""
        if not self.connected:
            return None
        # The service would decode a path. Here only the exact one counts, or a call could go by uncounted.
        exact = CALL.fullmatch(path)
        if not exact:
            return 403, canonical.write({"class": "refused", "reason": "only the calls of a machine go through here"})
        operation = exact[1]
        if raw is None:
            return 422, canonical.write(oversized("host", operation).body)
        call = found(raw).get("call")
        call = call if isinstance(call, dict) else {}
        if not self.act("before", before(operation, call)):
            return None
        answer = self.forward(path, proof, raw)
        if answer is None:
            return None
        said = found(answer[1])
        with self.lock:
            self.steps.update(after(operation, call, said) & set(STEPS))
        self.observer.answer(operation, call, answer[0], said)
        return answer if self.act("after", after(operation, call, said)) else None

    def forward(self, path, proof, raw):
        if self.target is None:
            return None
        conn = Within(self.target, self.patience)
        try:
            conn.connect()
        except OSError:
            conn.close()
            return None     # nothing reached the service
        try:
            conn.request("POST", path, raw, {"Authorization": proof, "Content-Type": "application/json"})
            got = conn.getresponse()
            return got.status, got.read()
        except (OSError, HTTPException):
            self.observer.silent()
            return None
        finally:
            conn.close()


def found(raw):
    try:
        said = json.loads(raw)
    except ValueError:
        return {}
    return said if isinstance(said, dict) else {}

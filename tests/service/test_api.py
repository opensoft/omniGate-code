"""Four ways in, each with its own check of who is calling."""

import json
from http.client import HTTPConnection
from threading import Thread

import pytest

from omnigate.service import canonical
from omnigate.service.api import WAYS, answer, server
from omnigate.service.identity import ROLES
from testkit.steps import running

scenario = pytest.mark.scenario


def test_each_way_accepts_only_its_own_role(world):
    w = world()
    people = w.people | {"host": w.identities["m1"], "decision": w.issuer.identity("decision", "anna", kind="person")}
    for way, operations in WAYS.items():
        for role, person in people.items():
            for operation in operations:
                status, said = w.ask(way, operation, {}, person)
                if role != way and not (way == "caller" and role == "stranger"):
                    assert (status, said["class"]) == (403, "refused"), (way, role, operation)


@pytest.mark.parametrize("way", sorted(set(ROLES) - set(WAYS)))
def test_another_part_has_no_way_in(world, way, caplog):
    """Its token is genuine, so the answer names what is wrong. Nothing fails."""
    w = world()
    status, said = w.ask(way, "status", {}, w.issuer.identity(way, f"test-{way}"))
    assert (status, said["class"], said["reason"]) == (422, "refused", "no such operation")
    assert not [r for r in caplog.records if r.exc_info]


@pytest.mark.parametrize("token", ["", "x.y", None])
def test_nobody_gets_in_without_a_proof(world, token):
    from omnigate.service.api import answer

    w = world()
    for way, operations in WAYS.items():
        for operation in operations:
            assert answer(w.service, way, operation, token, b"{}")[0] == 403


def test_a_machine_that_is_not_in_the_settings_is_refused(world):
    w = world()
    assert w.ask("host", "next", {}, w.issuer.identity("host", "m9"))[0] == 403


@scenario("A caller without access asks about a job")
def test_a_caller_does_not_learn_whether_a_job_exists(world):
    w = world()
    job, machine, entry = running(w)
    for operation, body, missing in (
        ("status", {"job": job}, {"job": "job-missing"}), ("evidence", {"job": job}, {"job": "job-missing"}),
        ("stop", {"job": job}, {"job": "job-missing"}),
        ("receipt", {"operation": w.requests[job]["operation"]}, {"operation": "op-missing"}),
    ):
        real = w.ask("caller", operation, body, w.people["stranger"])
        assert real[0] == 403 and real == w.ask("caller", operation, missing, w.people["stranger"])
    assert w.status(job)["stop"]["requested"] is None and entry and machine


def test_a_caller_sees_no_name_of_who_runs_its_job(world):
    w = world()
    job, machine, entry = running(w)
    hidden = {*w.machines, "writer", "open-bot", "host-pull", "text-worker"}
    seen = []

    def look():
        for operation, body in (
            ("status", {"job": job}), ("evidence", {"job": job}), ("receipt", {"operation": w.requests[job]["operation"]}), ("capabilities", {}),
        ):
            status, said = w.ask("caller", operation, body)
            assert status == 200
            seen.append(json.dumps(said))

    look()
    machine.work(entry, choice=entry["choice"] | {"copy": 9})
    entry["result"]["evidence"]["container-log-of-m1-writer-1"] = "sha256:" + "0" * 64
    machine.report_result(entry)
    look()
    waiting = w.job(facts={})
    seen.append(json.dumps(w.status(waiting)))
    assert not [s for s in seen if "container-log-of" in s] and any('"log"' in s for s in seen)
    for name in hidden:
        assert not [s for s in seen if f'"{name}"' in s or f"{name}:" in s], name


@scenario("A caller asks what is offered")
def test_the_capabilities(world):
    w = world()
    said = w.ask("caller", "capabilities")[1]
    assert set(said["operations"]) == set(WAYS["caller"])
    assert said["versions"]["request"] == ["provisional.omnigate.request.1"] and said["limits"]["offline_minutes"] == 60
    assert w.ask("caller", "capabilities", {}, w.people["stranger"])[0] == 200


@scenario("The effect is not known")
def test_a_failure_with_an_unknown_effect(world, server):
    w = world()
    job, _, _ = running(w)
    real = w.service.store.committed

    def cut(run):
        server.cut(w.database)
        raise __import__("psycopg").OperationalError("the connection is gone")

    w.service.store.committed = cut
    status, said = w.stop(job)
    assert (status, said["class"], said["job"], said["look"]) == (500, "unknown effect", job, "status")
    w.service.store.committed = real
    assert w.status(job)["stop"]["requested"]


@pytest.mark.parametrize("way, operation", [("caller", "nothing"), ("nobody", "status"), ("caller", "__class__")])
def test_an_unknown_operation(world, way, operation):
    w = world()
    status, said = w.ask(way, operation, {}, w.people["caller"])
    assert status in (403, 422) and said["class"] == "refused"


@pytest.mark.parametrize("body", [{"job": 7}, {"job": "x", "more": 1}, {}, {"job": "x" * 200}])
def test_a_request_in_the_wrong_form_is_named(world, body):
    w = world()
    status, said = w.ask("caller", "status", body)
    assert status == 422 and said["field"]


@pytest.mark.parametrize("operation, raw", [
    ("next", b"[]"), ("next", b"{"), ("next", b'{"marks":{},"call":{}}'), ("next", b'{"call":{}}'), ("nothing", b"{}"), ("started", None),
], ids=["no object", "no JSON", "wrong marks", "no marks", "no such operation", "wrong call"])
def test_a_malformed_call_says_so(world, operation, raw):
    """A machine has to know it without reading the reason, and it can do nothing with the caller's own way to look."""
    w = world()
    machine = w.machines["m1"]
    raw = raw or canonical.write({"marks": {"newest": machine.marks[-1], "known": machine.known}, "call": {}})
    status, said = answer(w.service, "host", operation, machine.token, raw)
    assert (status, said["class"], said.get("malformed")) == (422, "refused", True)


def test_a_refusal_for_another_reason_is_not_malformed(world):
    w = world()
    machine = w.machines["m1"]
    status, said = machine.call("permit", {"job": "job-nobody", "number": 1})
    assert status == 422 and "malformed" not in said


@pytest.fixture
def http(world):
    w = world()
    running = server(w.service, "127.0.0.1", 0)
    Thread(target=running.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def ask(method, path, token=None, raw=b"{}", **headers):
        conn = HTTPConnection("127.0.0.1", running.server_port, timeout=10)
        conn.request(method, path, raw, headers | ({"Authorization": f"Bearer {token}"} if token else {}))
        got = conn.getresponse()
        found = got.status, canonical.read(got.read()), dict(got.getheaders())
        conn.close()
        return found

    yield w, ask
    running.shutdown()
    running.server_close()


def test_over_http(http):
    w, ask = http
    token = w.people["caller"].token
    status, said, headers = ask("POST", "/caller/capabilities", token)
    assert status == 200 and said["mode"] == "standalone-test" and headers["Content-Type"] == "application/json"
    made = w.request()
    w.approve(made)
    assert ask("POST", "/caller/submit", token, canonical.write(made))[0] == 200


@pytest.mark.parametrize("method, path, raw, status", [
    ("GET", "/caller/capabilities", b"", 422), ("POST", "/", b"{}", 403), ("POST", "/caller/status", b"{", 422),
    ("POST", "/caller/status", b'{"job":"a","job":"b"}', 422), ("POST", "/caller/../operator/look", b"{}", 422),
    ("POST", "/caller/status", b"[]", 422), ("POST", "/caller/status", b"\xff", 422),
])
def test_a_wrong_http_request(http, method, path, raw, status):
    w, ask = http
    got, said, _ = ask(method, path, w.people["caller"].token, raw)
    assert got == status and said["class"] == "refused"


def test_a_request_that_is_too_large(http):
    w, ask = http
    conn_status = ask("POST", "/caller/submit", w.people["caller"].token, b"", **{"Content-Length": "99999999"})[0]
    assert conn_status == 422


def test_a_long_journal_may_be_sent(http):
    _, ask = http
    assert ask("POST", "/host/journal", None, b" " * (5 * 1024 * 1024))[0] == 403, "it was read, and nobody sent it"

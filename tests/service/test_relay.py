"""The wire of a combination test: it counts, loses answers and cuts contact at a named step."""

import socket
import threading
from http.client import HTTPConnection

import pytest

from omnigate.service import canonical
from omnigate.service.settings import NotStarted
from testkit.alone import over
from testkit.machine import OTHER, Lost, Machine
from testkit.relay import Relay
from testkit.serve import Served
from testkit.world import MADE

scenario = pytest.mark.scenario


@pytest.fixture
def served(server, tmp_path):
    made = []

    def make(**more):
        made.append(Served(server, ("127.0.0.1", 0), tmp_path / f"out-{len(made)}", **more))
        return made[-1]

    yield make
    for one in made:
        one.close()


def sent(host, port, path, raw=b"{}", token=""):
    conn = HTTPConnection(host, port, timeout=30)
    try:
        conn.request("POST", path, raw, {"Authorization": f"Bearer {token}"})
        got = conn.getresponse()
        return got.status, canonical.read(got.read())
    finally:
        conn.close()


def outsider(w, starts=None, file=None):
    """The made-up machine with nothing but the set-up file, over the network."""
    setup = canonical.read((file or w.setup_file).read_bytes())
    return Machine(setup, over(setup["service"]["url"], setup["machine"]["token"], 5), w.clock, starts or w.observer.only_starts(), w.work)


def released(w):
    machine = outsider(w)
    machine.health()
    job = w.order("job hello")["job"]
    entry = w.until(lambda: machine.take(job))
    w.until(lambda: machine.redeem(entry)["do"] == "start")
    return job, machine, entry


@scenario("A machine joins the test")
def test_a_machine_with_the_set_up_file_gets_a_job(served):
    w = served()
    machine = outsider(w)
    assert machine.health()["class"] == "accepted"
    job = w.order("job hello")["job"]
    entry = w.until(lambda: machine.take(job))
    machine.go(entry)
    w.until(lambda: w.order("status")["state"] == "verified")
    counts = w.order("counts")
    assert (counts["answers_with_input"], counts["permits_that_released_input"]) == (1, 1)
    assert w.observer.starts[job] == 1 and "starts" not in counts, "the wire does not show a start"
    assert counts["steps"]["about to start"] == counts["steps"]["result"] == 1


@scenario("A machine from another test calls")
def test_a_machine_from_an_earlier_test_is_refused_and_counted(served, tmp_path):
    first = served()
    old = tmp_path / "old.json"
    setup = canonical.read(first.setup_file.read_bytes())
    w = served()
    old.write_bytes(canonical.write(setup | {"service": canonical.read(w.setup_file.read_bytes())["service"]}))
    stranger = outsider(w, file=old)
    status, said = stranger.tell("health", {}, stranger.marks[-1], None)
    assert status == 403 and said["class"] == "refused"
    assert w.order("counts")["calls_of_strangers"] == 1
    assert outsider(w).health()["class"] == "accepted" and w.order("counts")["calls_of_strangers"] == 1


@scenario("An answer is lost on purpose")
def test_a_lost_answer_to_a_redemption(served):
    w = served()
    machine = outsider(w)
    machine.health()
    job = w.order("job hello")["job"]
    entry = w.until(lambda: machine.take(job))
    w.order("at after input lose")
    lost, act = [], w.wire.forward
    w.wire.forward = lambda *call: lost.append(act(*call)) or lost[-1]
    with pytest.raises(Lost):
        for _ in range(60):
            assert machine.redeem(entry)["do"] == "ask again"
            w.work()
    assert len(w.rows("SELECT * FROM redemptions")) == 1 and entry["state"] == "new"
    entry["steps"].clear()
    machine.write("something new since then")
    seen = []
    real = machine.send
    machine.send = lambda operation, body: seen.append(real(operation, body)) or seen[-1]
    assert machine.redeem(entry)["do"] == "start"
    assert [(status, said["class"]) for status, said in seen] == [(409, OTHER), (200, "accepted")]
    first = next(said for said in (canonical.read(raw) for _, raw in lost) if "inputs" in said)
    renewed = ("time", "worker_record")     # each answer has its own time and a fresh signed copy
    assert {k: v for k, v in first.items() if k not in renewed} == {k: v for k, v in seen[-1][1].items() if k not in renewed}
    counts = w.order("counts")
    assert (counts["answers_with_input"], counts["permits_that_released_input"], counts["most_values_for_one_permit"]) == (2, 1, 1)


@pytest.mark.parametrize("when, step", [("before", "about to start"), ("after", "about to start"), ("before", "started"), ("after", "started")])
def test_contact_is_cut_at_a_named_step(served, when, step):
    w = served()
    job, machine, entry = released(w)
    w.order(f"at {when} {step} cut")
    with pytest.raises(Lost):
        machine.start(entry) and machine.report_start(entry)
    allowed = bool(w.attempts(job)[0]["allowed"])
    assert allowed == ((when, step) != ("before", "about to start"))
    assert bool(w.attempts(job)[0]["started"]) == ((when, step) == ("after", "started"))
    with pytest.raises(Lost):
        machine.health()
    w.order("mend")
    if entry["state"] == "released":
        assert machine.start(entry)
    machine.report_start(entry)
    assert w.attempts(job)[0]["started"] and w.observer.starts[job] == 1


@pytest.mark.parametrize("what", ["stop", "withdraw"])
def test_the_factory_changes_right_before_the_last_word(served, what):
    w = served()
    job, machine, entry = released(w)
    w.order(f"at before about to start {what}")
    assert not machine.start(entry) and w.observer.starts[job] == 0
    machine.report_end(entry)
    w.until(lambda: w.status(job)["state"] in ("stopped", "held"))


def test_a_slow_answer(served):
    import time

    w = served()
    machine = outsider(w)
    w.order("at after next wait 0.5")
    before = time.monotonic()
    machine.next()
    assert time.monotonic() - before >= 0.5


def test_the_service_and_its_database_go_back_during_a_test(served):
    w = served()
    machine = outsider(w)
    machine.health()
    w.order("backup")
    w.order("job hello")
    w.order("restore")
    assert machine.health()["send"] == "journal"
    machine.send_journal()
    w.until(lambda: w.order("confirm")["class"] == "accepted")
    w.order("restart")
    assert machine.health()["class"] == "accepted"


def test_a_backup_while_the_service_keeps_coming_back(served):
    """The service works by itself in this kit, so it connects again as soon as a backup has cut it off."""
    import psycopg

    w = served()
    done = threading.Event()

    def come_back():
        while not done.is_set():
            try:
                with psycopg.connect(w.server.dsn(w.database), autocommit=True) as found:
                    while not done.is_set():
                        found.execute("SELECT 1")
            except psycopg.Error:
                pass

    threads = [threading.Thread(target=come_back) for _ in range(4)]
    for thread in threads:
        thread.start()
    try:
        saved = [w.backup() for _ in range(8)]
    finally:
        done.set()
        for thread in threads:
            thread.join()
    assert len(set(saved)) == 8
    machine = outsider(w)
    w.until(lambda: machine.health()["class"] == "accepted")


def test_only_the_calls_of_a_machine_go_through(served):
    w = served()
    host, port = w.wire.server.server_address
    for path in ("/operator/look", "/caller/capabilities", "/host/../operator/look", "/decision/show", "/"):
        assert sent(host, port, path, token=w.people["operator"].token)[0] == 403, path


@pytest.mark.parametrize("path", ["/host/re%64eem", "/host/redeem?x=1", "/host/redeem;x", "/host/redeem/", "/HOST/redeem", "/host/", "/host"])
def test_a_call_in_another_spelling_does_not_go_by_uncounted(served, path):
    """The service decodes a path. So the wire takes only the exact one."""
    w = served()
    _, machine, entry = released(w)
    before = w.order("counts")
    call = {"permit": entry["permit"], "proof": machine.proof(entry["permit"], entry["nonce"]), "nonce": entry["nonce"], "choice": entry["choice"]}
    raw = canonical.write({"marks": {"newest": machine.marks[-1], "known": machine.known}, "call": call})
    status, said = sent(*w.wire.server.server_address, path, raw, machine.token)
    assert status == 403 and "inputs" not in said and w.order("counts") == before


def test_a_release_whose_answer_never_came_is_noticed(served):
    """The service released the input, and the wire did not wait long enough to see it."""
    w = served()
    machine = outsider(w)
    machine.health()
    job = w.order("job hello")["job"]
    entry = w.until(lambda: machine.take(job))
    assert w.until(lambda: machine.redeem(entry)["do"] == "ask again")
    w.until(lambda: w.attempts(job)[0]["signout"] == "given")
    w.wire.patience = 0.1
    w.parts.factory.always("confirm", 0.4)
    with pytest.raises(Lost):
        machine.redeem(entry)
    w.until(lambda: w.rows("SELECT * FROM redemptions"))
    counts = w.order("counts")
    assert (counts["answers_with_input"], counts["calls_without_an_answer"]) == (0, 1)


def test_a_service_that_is_down_got_nothing(served):
    w = served()
    machine = outsider(w)
    w.wire.target = w.folder / "nobody"
    with pytest.raises(Lost):
        machine.next()
    assert w.order("counts")["calls_without_an_answer"] == 0


def test_the_wire_takes_what_the_service_takes(served):
    """A long journal passes, and a call that is too long gets the answer of the service."""
    w = served()
    machine = outsider(w)
    machine.health()
    host, port = w.wire.server.server_address
    long = b" " * (17 * 1024 * 1024)
    status, said = sent(host, port, "/host/journal", canonical.write({"call": {"lost": True}}) + long, machine.token)
    assert (status, said["class"]) == (200, "accepted")
    conn = HTTPConnection(host, port, timeout=5)
    conn.putrequest("POST", "/host/next")
    conn.putheader("Content-Length", str(4 * 1024 * 1024 + 1))
    conn.endheaders()
    got = conn.getresponse()
    assert (got.status, canonical.read(got.read())["malformed"]) == (422, True)
    conn.close()


def test_the_test_listens_on_the_named_address_only(served):
    w = served()
    port = w.wire.server.server_port
    assert w.wire.server.server_address[0] == "127.0.0.1"
    with pytest.raises(OSError), socket.create_connection(("127.0.0.2", port), timeout=2):
        pass
    with socket.create_connection(("127.0.0.1", port), timeout=2):
        pass


@pytest.mark.parametrize("host", ["", "0", "0x0", "0.0", "000.0.0.0", "0.0.0.0", "::"])
def test_the_test_never_listens_on_every_address(host):
    with pytest.raises(ValueError, match="name the one address"):
        Relay(host, 0, None)


def test_nothing_remains_after_the_test(server, tmp_path):
    w = Served(server, ("127.0.0.1", 0), tmp_path / "out")
    port, folder = w.wire.server.server_port, w.folder
    assert (w.setup_file.stat().st_mode & 0o777) == 0o600
    w.close()
    assert not w.setup_file.exists() and not w.command_file.exists() and not folder.exists()
    with pytest.raises(OSError), socket.create_connection(("127.0.0.1", port), timeout=2):
        pass
    assert not [t for t in threading.enumerate() if t is w.wire.thread]


@pytest.mark.parametrize("fault", ["the folder is a file", "the address is taken", "the service does not start"])
def test_nothing_remains_after_a_fault_during_the_start(server, tmp_path, fault):
    """The key of the service is written early. A later fault must not leave it behind."""
    out, address, more, before = tmp_path / "out", ("127.0.0.1", 0), {}, len(MADE)
    with socket.socket() as other:
        if fault == "the folder is a file":
            out.write_text("")
        elif fault == "the address is taken":
            other.bind(address)
            other.listen()
            address = other.getsockname()
        else:
            more = {"limits": {"offline_minutes": 1}}
        with pytest.raises((OSError, NotStarted)):
            Served(server, address, out, **more)
    (folder,) = MADE[before:]
    assert not folder.exists() and not (out / "machine.json").exists()


def test_an_old_file_that_others_can_read_gets_no_key(server, tmp_path):
    (tmp_path / "machine.json").write_text("{}")
    (tmp_path / "machine.json").chmod(0o644)
    with Served(server, ("127.0.0.1", 0), tmp_path) as w:
        assert (w.setup_file.stat().st_mode & 0o777) == 0o600


@pytest.mark.parametrize("line", ["at before input lose", "at after nothing lose", "at after next explode", "at sometime next lose", "nonsense", "at", "decide maybe"])
def test_a_wrong_order_changes_nothing(served, line):
    w = served()
    assert "error" in w.order(line) and w.wire.waiting == []


def test_each_order_says_what_it_does(served):
    said = served().order("help")
    assert all(said["orders"].values()) and {"job", "at", "cut", "stop", "withdraw"} <= set(said["orders"])

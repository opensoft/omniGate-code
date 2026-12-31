"""Versions that are broken on purpose, one for each group of tests.

Each one breaks one rule of the service and names the test that must notice it. This shows
that the tests can fail. `python -m testkit.broken NAME serve --settings FILE` starts one,
and only for a standalone test.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable

from omnigate.service import (
    admission, api, app, authority, callers, canonical, choice, closing, contact, formats, identity, isolation, operate,
    placement, ports, recovery, results, rules, settings, settle,
)
from omnigate.service.answers import Conflict, Refuse
from omnigate.service.records import mark, store


@dataclass(frozen=True)
class Broken:
    what: str       # what this version does wrong
    test: str       # the test that must notice it
    change: Callable


ALL = {}


def broken(name, test, what):
    def add(change):
        ALL[name] = Broken(what, "tests/service/" + test, change)
        return change
    return add


def apply(name):
    ALL[name].change()


@broken("used-permit", "test_release.py::test_a_permit_is_used_wrongly[new value]", "accepts a used permit a second time")
def _():
    real = choice.usable

    def usable(rows, at, machine, body, nonce, chosen, starting=False):
        try:
            return real(rows, at, machine, body, nonce, chosen, starting)
        except Conflict:
            attempt = closing.attempt_of(rows, body["job"], body["attempt"])
            return attempt, closing.redeemed(rows, attempt)
    choice.usable = usable


@broken("second-open-attempt", "test_records.py::test_one_open_attempt_for_a_job", "lets one job have two open attempts")
def _():
    real = store.schema
    store.schema = lambda mode: real(mode) + "\nDROP INDEX one_open_attempt;"


@broken("any-signature", "test_identity.py::test_a_signature_covers_the_whole_item", "takes every signature for a good one")
def _():
    identity.signed = lambda public, item, signature: True


@broken("still-mark", "test_mark.py::test_a_mark_moves_before_an_answer_leaves", "forgets to move the mark")
def _():
    real = mark.Mark.move
    mark.Mark.move = lambda self, change: real(self, change) if self.change is None else None


@broken("wrong-ring", "test_rules.py::test_every_shared_step_gets_the_same_decision_from_translated_records", "tells the ring rules a wrong charge")
def _():
    real = rules.attempt
    rules.attempt = lambda record: real(record) | {"charge": [0, 0, 0, 1]}


@broken("wide-limits", "test_start.py::test_a_wider_limit_is_refused[offline_minutes-61]", "starts with limits that no shared rule allows")
def _():
    settings.MOST.clear()


@broken("any-answer", "test_ports.py::test_a_failing_part_gives_no_answer[stranger-Stranger]", "uses an answer from another test run")
def _():
    identity.Checker.answer = lambda *said: None


@broken("any-form", "test_formats.py::test_a_missing_name_is_named[envelope.job_id]", "accepts a request in any form")
def _():
    formats.problem = admission.problem = api.problem = lambda name, item: None


@broken("one-level", "test_isolation.py::test_every_combination_of_facts", "gives every job the lowest isolation level")
def _():
    isolation.level = lambda facts: 1


@broken("own-approval", "test_admission.py::test_an_agent_may_not_approve_its_own_request[agent]", "lets an agent approve its own request")
def _():
    authority.own_approval = lambda approval: False


@broken("no-capacity", "test_placement.py::test_two_jobs_for_the_last_place", "does not count the places that are taken")
def _():
    authority.holds = lambda rows, machine: []


@broken("untested-program", "test_choice.py::test_a_listed_executor_without_a_test_is_refused[escape]", "accepts a program that was never tested on the machine")
def _():
    authority.covered = lambda svc, kind, facts: {authority.program(row) for row in svc.settings.executors[kind]}


@broken("second-launch", "test_restarts.py::test_a_stop_beside_the_launch[after the call launch]", "launches first and stores it afterwards")
def _():
    def launch(svc):
        with svc.store.read() as rows:
            new = rows.all("SELECT * FROM attempts WHERE state = 'open' AND launched IS NULL")
        for attempt in new:
            job, number, machine = closing.spot(attempt)
            placement.launcher_for(svc, svc.settings.machines[machine]).launch({"job": job, "attempt": number, "machine": machine})
            with svc.store.change() as tx:
                tx.set("attempts", closing.key(attempt), launched=tx.at)
    app.STEPS = tuple(launch if step is placement.launch else step for step in app.STEPS)


@broken("repeated-launch", "test_launch.py::test_a_silent_launcher_is_not_asked_again[lost]", "asks a silent launcher again")
def _():
    real = placement.launch

    def launch(svc):
        real(svc)
        with svc.store.change() as tx:
            tx.conn.execute("UPDATE attempts SET launched = NULL WHERE state = 'open' AND choice IS NULL")
    app.STEPS = tuple(launch if step is real else step for step in app.STEPS)


@broken("free-on-decision", "test_closing.py::test_a_proof_after_the_decision", "frees a place when somebody decides")
def _():
    real = closing.close

    def close(svc, tx, attempt, how, **said):
        closing.release(tx, *closing.spot(attempt), how)
        return real(svc, tx, attempt, how, **said)
    closing.close = close


@broken("quick-stop", "test_stops.py::test_a_stop_after_the_release_does_not_free_the_place", "takes a request to stop for a confirmed stop")
def _():
    real = closing.stop

    def stop(svc, tx, job, who):
        real(svc, tx, job, who)
        attempt = tx.one("SELECT * FROM attempts WHERE job = %s AND state <> 'closed'", job["job"])
        if attempt:
            closing.close(svc, tx, attempt, "never started")
    closing.stop = stop


@broken("back-and-forth", "test_returns.py::test_a_returned_permit[placed]", "sends a job back to the machine that returned it")
def _():
    closing.turned_down = lambda tx, attempt, why: None


@broken("always-go-on", "test_contact.py::test_work_on_a_closed_attempt_is_told_to_stop", "lets a machine go on with a closed attempt")
def _():
    contact.halted = lambda rows, at, machine, attempt, job: None


@broken("any-result", "test_results.py::test_a_result_that_differs_from_the_order[change0]", "does not compare a result with the approved order")
def _():
    results.differs = lambda attempt, record, body: []


@broken("anybody-decides", "test_settle.py::test_the_wrong_person[olga]", "lets everybody settle a held attempt")
def _():
    settle.role = lambda svc, who, job: {"role": "approver", "approver": who["name"]}


@broken("no-freeze", "test_operator.py::test_a_freeze_stops_launches_and_nothing_else", "says that launches are frozen and goes on")
def _():
    operate.switch = lambda svc, who, frozen: {"class": "accepted"}


@broken("old-permits", "test_recovery.py::test_a_stop_or_refusal_after_a_recovery_proves_nothing[stop]", "takes an unused permit from before a recovery for proof")
def _():
    closing.unused = lambda tx, attempt: closing.redeemed(tx, attempt) is None


@broken("lost-places", "test_lost_records.py::test_a_lost_attempt_of_a_known_job", "forgets the place of a lost attempt")
def _():
    real = recovery.enlist

    def enlist(svc, tx, name, number, machine, lost, **more):
        real(svc, tx, name, number, machine, lost, **more)
        closing.release(tx, name, number, machine, "forgotten")
    recovery.enlist = enlist


@broken("new-key", "test_lost_answers.py::test_several_lost_answers_in_a_row[factory-sign_out]", "repeats a call as a new one")
def _():
    real, asked = ports.Part.ask, []

    def ask(self, call, body=None):
        if body and "key" in body:
            asked.append(call)
            body = body | {"key": f"{body['key']}:{len(asked)}"}
        return real(self, call, body)
    ports.Part.ask = ask


@broken("talkative", "test_api.py::test_a_caller_does_not_learn_whether_a_job_exists", "tells a caller which jobs of others exist")
def _():
    real = callers.visible

    def visible(rows, who, job):
        if rows.one("SELECT 1 FROM jobs WHERE job = %s", job) is None:
            raise Refuse("there is no such job")
        return real(rows, who, job)
    callers.visible = visible


@broken("wrong-use", "test_normal_job.py::test_one_job_through_the_real_program", "records the opposite of what the domain decided")
def _():
    real = app.HANDLERS["domain", "use"]
    app.HANDLERS["domain", "use"] = lambda svc, message, answer: real(svc, message, answer | {"approved": not answer["approved"]})


@broken("one-factory", "test_factories.py::test_the_same_test_in_each_factory[dental-practice-test_a_failed_command_is_a_verified_result_too]", "knows one kind of machine by name")
def _():
    real = placement.options
    placement.options = lambda svc, job: [(m, p) for m, p in real(svc, job) if svc.settings.machines[m] == "linux"]


# What the independent review of the first version found, so that it cannot come back.


@broken("other-work", "test_release.py::test_whatever_ends_before_the_redemption_stops_it[kind of work]", "does not ask again which work the ring permits")
def _():
    authority.permitted = lambda record, ring, data: []


@broken("hidden-loss", "test_recovery.py::test_a_journal_that_is_lost_in_a_recovery_is_shown_as_missing", "does not say that a journal is lost")
def _():
    closing.missing = lambda rows: [m["machine"] for m in rows.all("SELECT machine FROM machines WHERE NOT compared")]


@broken("used-approval", "test_recovery.py::test_an_approval_that_lost_work_may_have_used_is_not_a_new_one[False]", "takes an approval from before a recovery for a new one")
def _():
    app.HANDLERS["approval", "approval"] = lambda svc, message, answer: recovery.learned(svc, message, {"approval": None})


@broken("refused-question", "test_recovery.py::test_a_refused_question_does_not_make_a_used_approval_new", "takes every refusal for the answer that a job has no approval")
def _():
    real = ports.Approval.ask

    def ask(self, call, body=None):
        try:
            return real(self, call, body)
        except ports.Refused:
            if call != "approval":
                raise
            return {"approval": None}

    ports.Approval.ask = ask


@broken("early-reader", "test_mark.py::test_nobody_acts_on_a_change_before_its_mark_has_moved", "acts on a change before its mark has moved")
def _():
    store.Store.settle = lambda self, run: None


@broken("one-bad-call", "test_results.py::test_a_part_that_never_answers_about_one_job_does_not_keep_the_others", "waits for one call before it makes the others")
def _():
    class Forgets(dict):
        def __setitem__(self, name, value):
            pass

    real = app.Service.send

    def send(self):
        self.behind = Forgets()
        real(self)
    app.Service.send = send
    app.STEPS = tuple(send if step is real else step for step in app.STEPS)


@broken("hasty-stop", "test_recovery.py::test_a_stop_in_the_freeze_is_not_confirmed_before_the_comparison", "confirms a stop before anybody has compared the records")
def _():
    callers.over = lambda rows, job, attempts: all(a["proof"] or a["closed"] == "never started" for a in attempts if not a["rebuilt"])


@broken("old-news", "test_recovery.py::test_another_restore_while_the_parts_are_asked", "uses answers from before a restore after it")
def _():
    @contextmanager
    def pinned(self):
        yield
    store.Store.pinned = pinned


@broken("late-look", "test_contact.py::test_a_restore_before_the_last_look_lets_no_input_leave[another request]", "lets input leave when another request noticed a restore first")
def _():
    real = store.Store.read

    @contextmanager
    def read(self):
        pin, self.mine.recovery = getattr(self.mine, "recovery", None), None
        with real(self) as rows:
            self.mine.recovery = pin
            yield rows
    store.Store.read = read


# What a real machine side needs. See the change add-omnimanager.


@broken("short-limits", "test_start.py::test_an_offline_limit_that_ends_healthy_jobs_is_refused[4]", "starts with an offline limit that ends healthy jobs")
def _():
    settings.LEAST.clear()


@broken("any-journal", "test_journals.py::test_a_call_with_another_journal_mark_changes_nothing[next-call1]", "takes over the journal mark of a machine that was set back")
def _():
    real = mark.Journals.keep
    mark.Journals.keep = lambda self, machine, known, newest: (real(self, machine, self.of(machine), newest), known)[1]


@broken("late-journal", "test_journals.py::test_a_journal_mark_is_on_the_disk_before_the_call_is_carried_out", "stores a journal mark only in its memory")
def _():
    mark.write = lambda path, raw, real=mark.write: None if path.parent.name == "journals" else real(path, raw)


@broken("no-last-word", "test_last_word.py::test_something_has_changed[a stop]", "lets every start go ahead")
def _():
    real = contact.still
    contact.still = lambda svc, tx, machine, body, *more: (
        None, real(svc, tx, machine, body, *more)[1] or closing.attempt_of(tx, body["job"], body["attempt"])
    )


@broken("forgotten-word", "test_last_word.py::test_a_machine_that_denies_an_allowed_start", "forgets that it said to go on with a start")
def _():
    real = closing.attempt_of

    def attempt_of(*said):
        row = real(*said)
        return row and row | {"allowed": None}
    closing.attempt_of = attempt_of


@broken("sent-is-there", "test_contact.py::test_a_lost_answer_with_a_new_copy_ends_no_healthy_job", "takes a signed copy that it sent for one that arrived")
def _():
    real = contact.attend
    contact.attend = lambda svc, machine, job, number, running, **more: real(svc, machine, job, number, running)


@broken("hopeful", "test_reports.py::test_a_proof_before_the_comparison_can_count_later", "says that a proof counts when it does not")
def _():
    closing.counted = lambda how: {"proof": True}


@broken("any-denial", "test_closing.py::test_a_proof_that_contradicts_itself_closes_nothing[more0]", "believes a machine that contradicts itself")
def _():
    closing.contradicts = lambda proof: False


@broken("second-word", "test_closing.py::test_a_proof_that_contradicts_itself_closes_nothing[more1]", "believes a machine that leaves its contradiction out the second time")
def _():
    real = closing.denied
    closing.denied = lambda attempt, lost: real(attempt and attempt | {"may_have_started": False}, lost)


@broken("any-words", "test_closing.py::test_words_about_a_permit_that_was_never_redeemed_do_not_keep_it_from_expiring[ended-more0]", "holds an attempt that never got its input")
def _():
    closing.doubt = lambda svc, tx, attempt, lost: attempt and closing.hold(svc, tx, attempt, "a contradiction")


@broken("line-end", "test_formats.py::test_nothing_may_follow_a_name_or_a_digest[\\n]", "takes a name with a line end after it")
def _():
    formats.Format = formats.Draft202012Validator


@broken("forgotten-start", "test_last_word.py::test_a_denied_start_of_an_attempt_that_was_lost_completely", "forgets a start that only a journal shows")
def _():
    recovery.STARTED = set()


@broken("other-order", "test_examples.py::test_the_service_itself_makes_the_same_bytes", "writes the names in a message in another order")
def _():
    real = canonical.write

    def turned(item):
        if isinstance(item, dict):
            return {name: turned(item[name]) for name in sorted(item, reverse=True)}
        return [turned(value) for value in item] if isinstance(item, list) else item
    canonical.write = lambda item: canonical.json.dumps(turned(item), separators=(",", ":"), ensure_ascii=False).encode() if item else real(item)


@broken("quiet-fault", "test_api.py::test_a_malformed_call_says_so[no JSON]", "does not say that the call itself is at fault")
def _():
    api.Unusable = Refuse


@broken("any-date", "test_formats.py::test_a_moment_that_does_not_exist_is_a_fault_of_the_call[2026-02-30T00:00:00Z]", "takes a day that does not exist")
def _():
    formats.DATES.checkers.clear()


@broken("spelled-wire", "test_relay.py::test_a_call_in_another_spelling_does_not_go_by_uncounted[/host/re%64eem]", "lets a call through that it does not recognize")
def _():
    import re

    from testkit import relay

    relay.CALL = re.compile("/host/([^/]+)")


@broken("open-wire", "test_relay.py::test_only_the_calls_of_a_machine_go_through", "lets every call through to the service")
def _():
    from testkit import relay

    def carry(self, path, proof, raw):
        return self.forward(path, proof, raw)
    relay.Relay.carry = carry

"""The published examples for the machine side, with their exact bytes, digests and signatures.

`python -m testkit.examples` writes them again. Their keys exist for these examples only. Every
value is fixed, so a changed file means that the messages have changed.
"""

import json
from copy import deepcopy
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnigate.service import api, canonical
from omnigate.service.identity import sign, text
from omnigate.service.placement import ADDED_LATER, NOT_USED

FOLDER = Path(__file__).parents[1] / "examples" / "machine"
ISSUER, SERVICE, MACHINE, STRANGER = (Ed25519PrivateKey.from_private_bytes(bytes([n]) * 32) for n in (1, 2, 3, 4))
MODE, RUN = "combination-test", "run-example"
JOB, NAME, LEASE = "job-example", "m1", "lease-m1-1"
# A text that programs count and write differently: an emoji, a letter with a separate accent, two
# ends of a line, a tab, a control character, a character that has to be escaped, and a line separator.
INPUT = "Grüße 👩‍🚀 e\u0301\r\nsecond line\twith a tab\n\u0001 \"quoted\" \\ \u007f\u2028end"

COMMAND = {
    "version": "provisional.omnigate.command.1", "image": canonical.digest("an example image"),
    "run": ["/usr/bin/rev", "--text", "ü"], "inputs": ["text"], "output": "output.txt",
}


def public(key):
    return key.public_key().public_bytes_raw().hex()


def program(name):
    return {"name": name, "version": "1", "digest": canonical.digest(f"{name} 1")}


def signed(key, body):
    return {"body": body, "signature": sign(key, body)}


ORDER = {"command": canonical.digest(COMMAND), "actions": ["read-input", "Text 👍 umdrehen"], "addresses": [], "scope": "text"}
CHOICE = {"worker": "writer", "version": "1", "copy": 1, "binding": 1, "executor": program("open-bot")}
PERMIT = {
    "version": "provisional.omnigate.permit.1", "permit": "p-0123456789abcdef0123456789abcdef", "mode": MODE, "run": RUN,
    "recovery": 1, "job": JOB, "attempt": 1, "machine": NAME, "lease": {"id": LEASE, "profile": "successor"},
    "skill": "turn-text", "profile": "text-worker", "policy": "policy-1", "ring": "alpha", "class": "standard", "level": 1,
    "launcher": program("host-pull"), "inputs": {"text": canonical.digest(INPUT)}, "job_digest": canonical.digest("an example job"),
    "order": canonical.digest(ORDER), "command": canonical.digest(COMMAND), "issued": "2026-01-05T10:00:00Z",
    "expires": "2026-01-05T10:10:00Z", "start_by": "2026-01-05T10:15:00Z", "run_by": "2026-01-05T11:15:00Z",
    "offline_minutes": 60, "added_later": list(ADDED_LATER), "not_used": list(NOT_USED),
}
RECORD = {
    "job": JOB, "attempt": 1, "machine": NAME, "worker": "writer", "copy": 1, "until": "2026-01-05T11:00:00Z", "mode": MODE,
}
PROOF = {"host": NAME, "lease": LEASE, "permit": PERMIT["permit"], "nonce": "n-0123456789abcdef", "at": "2026-01-05T10:00:05Z"}
WHO = {"run": RUN, "role": "host", "name": NAME, "key": public(MACHINE)}
TOKEN = text(canonical.write(WHO)) + "." + sign(ISSUER, WHO)
MARKS = [canonical.digest(f"line {n} of an example journal") for n in range(3)]
AT = "2026-01-05T10:00:05.123Z"
SPOT = {"job": JOB, "number": 1}

PLAIN = {
    "names in the order of their code points": {"b": 1, "a": 2, "Z": 3, "ä": 4, "": 5, "a1": 6, "a\"b": 7},
    "names beyond the first 65,536 characters": {"😀": 1, "ﬁ": 2, "\ue000": 3, "z": 4},
    "characters that are escaped, and those that are not": "\"\\/\b\f\n\r\t\u0001\u001f\u007f\u0080\u2028\u2029é😀",
    "one character that is written in two ways": ["é", "e\u0301"],
    "numbers and words": [0, -1, 9007199254740991, True, False, None, "", [], {}],
    "one inside the other": {"list": [{"y": [], "x": {}}, "x"], "deep": {"b": {"b": 1, "a": 2}, "a": []}},
}

# What no program may read as one of these messages. JSON itself lets the first three through.
UNREADABLE = {
    "a name stands twice": '{"a":1,"a":1}',
    "a text holds U+0000": '"\\u0000"',
    "a text holds half of a pair": '"\\ud83d"',
    "a word that is no JSON": "NaN",
    "nothing at all": "",
}


def exact(value):
    """A value with the bytes that a digest or signature is made from."""
    raw = canonical.write(value)
    return {"value": value, "bytes": raw.decode(), "digest": canonical.digest(raw)}


def altered(message, *steps, to):
    """The same signature under another body."""
    made = deepcopy(message)
    part = made["body"]
    for step in steps[:-1]:
        part = part[step]
    part[steps[-1]] = to
    return made


def flipped(message):
    """One bit of the signature is another one."""
    first = message["signature"][0]
    return message | {"signature": ("A" if first != "A" else "B") + message["signature"][1:]}


def files():
    permit, record = signed(SERVICE, PERMIT), signed(SERVICE, RECORD)
    proof = PROOF | {"signature": sign(MACHINE, PROOF)}
    onward = [SPOT | {"do": "go on"}]
    standing = [onward[0] | {"worker_record": record}]
    good = {"class": "accepted", "time": AT}
    marks = {"newest": MARKS[2], "known": MARKS[1]}
    report = {
        "at": "2026-01-05T10:00:05Z", "online": True, "idle": True, "battery": False, "zone": "Etc/UTC", "enforced": True,
        "safe": [2000, 2**31, 2**33, 1], "policy_limit": [2000, 2**31, 2**33, 1], "quantum": [1, 1, 1, 1],
        "copies": [{"worker": "writer", "version": "1", "copy": 1, "profile": "text-worker"}],
    }
    output = INPUT[::-1]
    ended = {
        "what": "ended", "journal_closed": True, "nothing_remains": True, "input_received": True,
        "ended_by": "the run deadline", "command": "ran", "used": {"seconds": 3600, "cpu_ms": 900},
    }
    result = {
        "attempt": SPOT, "choice": CHOICE, "source": "source-alpha", "ring": "alpha", "profile": "text-worker",
        "actions": ORDER["actions"], "addresses": [], "scope": "text", "command": PERMIT["command"], "inputs": PERMIT["inputs"],
        "exit": 0, "evidence": {"log": canonical.digest("an example log")}, "used": {"seconds": 3, "cpu_ms": 900},
    }
    calls = {
        "health": [
            {"report": report, "attempts": [SPOT | {"running": False, "until": RECORD["until"]}], "start": SPOT},
            {"report": report | {"not_fit": "Linux does not answer"}, "attempts": []},
        ],
        "next": [{}],
        "permit": [SPOT],
        "redeem": [{"permit": permit, "proof": proof, "nonce": PROOF["nonce"], "choice": CHOICE}],
        "return": [{
            "permit": permit, "why": "no worker copy fits",
            "proof": {"what": "never started", "journal_closed": True, "nothing_remains": True, "input_received": False},
        }],
        "started": [SPOT],
        "result": [
            result | {"output": {"digest": canonical.digest(output), "content": output}},
            result | {"exit": 1, "failed": "it left a folder in place of its output"},
        ],
        "ended": [
            # A file could not be removed yet. The second proof follows once the slot is empty.
            {"attempt": SPOT, "proof": ended | {"nothing_remains": False}},
            {"attempt": SPOT, "proof": ended},
            # The input was not the one in the permit, so nothing was started.
            {"attempt": SPOT, "proof": {"what": "ended", "journal_closed": True, "nothing_remains": True, "input_received": True, "command": "did not run"}},
        ],
        "journal": [
            {"entries": [SPOT | {
                "ring": "alpha", "profile": "text-worker", "worker": "writer", "copy": 1, "proof": ended,
                "steps": ["choice accepted", "input received", "start allowed", "start reported"],
            }]},
        ],
    }
    refused = {"class": "refused", "time": AT}
    wrong_form = refused | {"reason": "the request has the wrong form", "malformed": True}
    calm = good | {"attempts": [], "out_of_service": False}
    answers = {
        "health": [
            calm, calm | {"attempts": standing},
            calm | {"start": SPOT | {"do": "go on"}}, calm | {"start": SPOT | {"do": "stop", "reason": "a stop was requested"}},
            calm | {"attempts": [SPOT | {"do": "stop", "reason": "the run deadline has passed"}]},
            calm | {"send": "journal"}, calm | {"out_of_service": True},
        ],
        "next": [good | {"launch": {"job": JOB, "attempt": 1, "machine": NAME}}, good | {"launch": None}],
        "permit": [good | {"permit": permit}],
        "redeem": [
            {"do": "ask again", "class": "waiting", "time": AT},
            {"do": "choose again", "reason": "the worker copy is not bound to this machine", "choice_at_fault": True, "choices_left": 2, **refused},
            {"do": "choose again", "reason": "launches are frozen", "choice_at_fault": False, "choices_left": 2, **refused},
            good | {
                "do": "start", "permit": PERMIT["permit"], "choice": CHOICE, "command": PERMIT["command"], "order": ORDER,
                "inputs": {"text": INPUT}, "worker_record": record, "source": "source-alpha", "evidence": ["log"],
            },
        ],
        "return": [good | {"proof": True}],
        "started": [good | {"attempts": standing}],
        "result": [good | {"result": "waiting", "attempts": onward}, good | {"result": "refused", "proof": True}, good | {"result": "recorded", "attempts": onward}],
        "ended": [good | {"proof": True}, good | {"proof": False, "later": True}, good | {"proof": False, "later": False, "attempts": onward}],
        "journal": [good, good | {"proof": False, "later": True}],
    }
    rows = [
        {"operation": name, "path": f"/host/{name}"} | exact({"marks": marks, "call": call}) for name, rows in calls.items() for call in rows
    ] + [{"operation": "journal", "path": "/host/journal"} | exact({"call": {"lost": True}})]
    return {
        "wire.json": {
            "about": "One whole request as it travels, and the most that one request may have.",
            "request": {
                "method": "POST", "path": rows[0]["path"], "body": rows[0]["bytes"],
                "headers": {
                    "Authorization": f"Bearer {TOKEN}", "Content-Length": str(len(rows[0]["bytes"].encode())), "Content-Type": "application/json",
                },
            },
            "most_bytes": {"journal": api.JOURNAL, "every other operation": api.MOST},
        },
        "canonical.json": [{"what": what} | exact(value) for what, value in PLAIN.items()],
        "unreadable.json": [{"what": what, "bytes": raw} for what, raw in UNREADABLE.items()],
        "keys.json": {
            "about": "These keys exist for the examples only. Use them for nothing else.",
            "issuer": public(ISSUER), "service": public(SERVICE), "machine": public(MACHINE), "stranger": public(STRANGER),
            "machine_private": MACHINE.private_bytes_raw().hex(),
        },
        "command.json": exact(COMMAND),
        "permit.json": {
            "signed_by": "service", "message": permit, "bytes": canonical.write(PERMIT).decode(), "digest": canonical.digest(PERMIT),
            "changed": [
                {"what": "it is for another machine", "message": altered(permit, "machine", to="m2")},
                {"what": "it ends later", "message": altered(permit, "expires", to="2026-01-05T10:10:01Z")},
                {"what": "it has another input", "message": altered(permit, "inputs", "text", to=canonical.digest("another text"))},
                {"what": "it lacks one of its needs", "message": altered(permit, "not_used", to=list(NOT_USED[1:]))},
                {"what": "it is for real work", "message": altered(permit, "mode", to="real-work")},
                {"what": "its number is written as text", "message": altered(permit, "attempt", to="1")},
                {"what": "somebody else signed it", "message": signed(STRANGER, PERMIT)},
                {"what": "one bit of its signature is another one", "message": flipped(permit)},
            ],
        },
        "worker-record.json": {
            "signed_by": "service", "message": record, "bytes": canonical.write(RECORD).decode(), "digest": canonical.digest(RECORD),
            "changed": [
                {"what": "it holds longer", "message": altered(record, "until", to="2026-01-05T12:00:00Z")},
                {"what": "it is for another copy", "message": altered(record, "copy", to=2)},
                {"what": "the machine signed it itself", "message": signed(MACHINE, RECORD)},
                {"what": "one bit of its signature is another one", "message": flipped(record)},
            ],
        },
        "host-proof.json": {
            "about": "A machine makes this for each redemption. The signature covers everything beside it.",
            "signed_by": "machine", "message": signed(MACHINE, PROOF), "sent": proof,
            "bytes": canonical.write(PROOF).decode(), "digest": canonical.digest(PROOF),
            "changed": [{"what": "it has another one-time value", "message": altered(signed(MACHINE, PROOF), "nonce", to="n-other")}],
        },
        "calls.json": rows,
        "answers.json": [
            {"operation": name, "status": 200, "answer": row} for name, given in answers.items() for row in given
        ] + [
            {"operation": "redeem", "status": 409, "answer": {
                "do": "stop", "reason": "the service has already said to go on with this start", "start_allowed": True, **refused,
            }},
            {"operation": "redeem", "status": 422, "answer": {
                "do": "stop", "reason": "no choice is left for this permit", "choice_at_fault": False, **refused,
            }},
            {"operation": "redeem", "status": 403, "answer": {"do": "stop", "reason": "the host proof is not genuine", **refused}},
            {"operation": "return", "status": 422, "answer": refused | {
                "reason": "the input was already released", "proof": False, "later": False, "attempts": onward,
            }},
            {"operation": "permit", "status": 422, "answer": refused | {"reason": "the machine is out of service"}},
            {"operation": "health", "status": 403, "answer": refused | {"reason": "this machine is not in the settings"}},
        ] + [
            {"operation": "next", "status": 409, "answer": {
                "class": "other journal mark", "reason": "the service has another journal mark of this machine", "journal": found, "time": AT,
            }} for found in (MARKS[2], None, "lost")
        ] + [
            {"operation": "health", "status": 422, "answer": wrong_form | {"field": "health.report"}},
            {"operation": "health", "status": 422, "answer": wrong_form | {"reason": "the request is not usable JSON: a name stands twice in one object"}},
            {"operation": "permit", "status": 503, "answer": {"class": "no effect, send again", "reason": "the records cannot be read now", "time": AT}},
            {"operation": "ended", "status": 500, "answer": {"class": "unknown effect", "reason": "the records failed", "time": AT}},
        ],
        "machine.json": {
            "version": "provisional.omnigate.machine.1", "mode": MODE, "run": RUN,
            "service": {"url": "http://192.0.2.10:8080", "key": public(SERVICE)},
            "machine": {"name": NAME, "kind": "linux", "token": TOKEN, "key": MACHINE.private_bytes_raw().hex()},
            "lease": {"lease": LEASE, "expires": "2026-01-06T10:00:00Z"},
            "copies": [report["copies"][0] | {"binding": 1}], "executor": program("open-bot"),
            "limits": {name: report[name] for name in ("zone", "safe", "policy_limit", "quantum")},
            "commands": [{"command": canonical.digest(COMMAND), "file": "turn-text.json"}],
        },
    }


def written(value):
    """ASCII only, so that no editor and no tool changes a character on the way."""
    return json.dumps(value, indent=1, ensure_ascii=True) + "\n"


def digest():
    """One digest for all of them. The list of changes names it."""
    return canonical.digest({name: canonical.digest((FOLDER / name).read_bytes()) for name in sorted(files())})


if __name__ == "__main__":
    for name, value in files().items():
        (FOLDER / name).write_text(written(value))
    print(digest())

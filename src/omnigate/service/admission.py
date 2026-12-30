"""Take a request in, or refuse it before anything is reserved."""

import logging
import re

from . import authority, canonical, isolation
from .answers import Again, Conflict, Forbid, Refuse, Unknown
from .formats import problem, schema
from .ports import Refused, Silent, Stranger

log = logging.getLogger(__name__)
REQUEST = "provisional.omnigate.request.1"
JOB = "fixed-command"
NOT_COVERED = "no current approval covers this request"
# Words that ask for something this version does not offer, wherever the envelope has them.
NEEDS = {
    "accelerator", "agent", "copy", "credential", "data_location", "device", "executor", "gpu", "hardware", "host",
    "key", "launcher", "location", "lookup", "machine", "maintenance", "model", "node", "outside_change", "persona",
    "priority", "provider", "residency", "sandbox", "secret", "temporary_host_record", "urgency", "worker", "worker_copy",
}
ENDINGS = {"id", "ids", "ref", "refs", "reference", "references", "name", "names"}
RING_NAMES = {"ring", "rings", "ring_id", "ring_ids", "omnigate_ring"}


def unsupported(said):
    """Every name in the request that this version does not know or does not offer."""
    found = []
    for fault in schema("request").iter_errors(said):
        path = [str(step) for step in fault.absolute_path]
        if fault.validator == "additionalProperties" and isinstance(fault.instance, dict):
            known = fault.schema.get("properties", {})
            found += [".".join([*path, name]) for name in fault.instance if name not in known]
        elif fault.validator == "maxProperties":
            found += [".".join([*path, name]) for name in fault.instance]
        elif fault.validator == "const":
            found.append(f"{'.'.join(path)}={fault.instance}")
    envelope = said.get("envelope") if isinstance(said.get("envelope"), dict) else {}
    kind = envelope.get("job_type")
    if kind is not None and kind != JOB:
        found.append(f"envelope.job_type={kind}")
    if envelope.get("cross_layer_requirements"):
        found.append("envelope.cross_layer_requirements")
    asked = envelope.get("worker_requirements")
    ids = asked.get("capability_ids") if isinstance(asked, dict) else None
    for name in ids if isinstance(ids, list) else []:
        if name != JOB:
            found.append(f"envelope.worker_requirements.capability_ids={name}")
    return sorted({*found, *needs(envelope, "envelope")})


def needs(item, path):
    """Every name in the envelope that asks for something else, however it is written."""
    if isinstance(item, list):
        return [name for value in item for name in needs(value, path)]
    if not isinstance(item, dict):
        return []
    found = []
    for name, value in item.items():
        word = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower().replace("-", "_").replace(" ", "_")
        words = word.split("_")
        while len(words) > 1 and words[-1] in ENDINGS:
            words.pop()
        word = "_".join(words)
        here = f"{path}.{name}"
        found += [here] if {word, word.removesuffix("s")} & NEEDS else needs(value, here)
    return found


def misplaced_ring(item):
    """The ring in a part of the envelope that only describes."""
    if isinstance(item, dict):
        return any(k in RING_NAMES or misplaced_ring(v) for k, v in item.items())
    return isinstance(item, list) and any(map(misplaced_ring, item))


def content(said):
    """Checks that need nobody else. Raises the refusal."""
    if not isinstance(said, dict):
        raise Refuse("the request is not a JSON object")
    record, envelope = said.get("record"), said.get("envelope")
    ring = record.get("ring") if isinstance(record, dict) else None
    if isinstance(record, dict) and not isinstance(ring, str):
        elsewhere = misplaced_ring(envelope)
        why = "it stands in a field that only describes" if elsewhere else "exactly one is needed"
        raise Refuse(f"the job names no usable ring: {why}")
    names = unsupported(said)
    if names:
        raise Refuse("this version does not support what the request needs", unsupported=names)
    if misplaced_ring(envelope):
        raise Refuse("the job names no usable ring: it is named more than once")
    wrong = problem("request", said)
    if wrong:
        raise Refuse("the request has the wrong form", field=wrong[0])
    if record["order"]["command"] != record["command"]:
        raise Refuse("the work order names another command")
    if record["facts"].get("network") == "none" and record["order"]["addresses"]:
        raise Refuse("the work order names addresses, and the facts say that the job uses no network")
    inputs = said.get("inputs", {})
    if {name: canonical.digest(text) for name, text in inputs.items()} != record.get("inputs", {}):
        raise Refuse("the input does not have the digests that the record names")
    if record["facts"].get("credentials") not in (None, "none"):
        raise Refuse("this version does not support what the request needs", unsupported=["record.facts.credentials"])
    found = isolation.level(record["facts"])
    if found and found > 1:
        raise Refuse("this version does not support what the request needs", unsupported=[f"isolation level {found}"])


def ring(svc, said, digest):
    """Refuse a ring that no machine has selected or that does not permit this job."""
    record = said["record"]
    name = record["ring"]
    try:
        found = svc.rings.ring(name)
        if not (found and selected(svc, name)):
            raise Refuse("the job names no usable ring: no machine has selected it")
        data = record["facts"].get("data")
        wrong = authority.permitted(record, found, data)
        if wrong:
            raise Refuse(wrong[0])
        release = svc.rings.release(said["envelope"]["job_id"], digest, data, record["source"], name)
        if data is not None and not release["passed"]:
            raise Refuse("the data of this job is not released for the ring")
    except (Silent, Stranger, Refused) as fault:
        log.info("ring %s: %s", name, fault)
        raise Again("the ring cannot be checked now") from fault


def selected(svc, ring):
    """Whether a machine has selected this ring. A machine that nobody knows has not."""
    fault = None
    for machine in svc.settings.machines:
        try:
            if ring in svc.rings.machine(machine)["plan"]["selected"]:
                return True
        except Refused:
            continue
        except (Silent, Stranger) as silent:
            fault = silent
    if fault:
        raise fault
    return False


def submit(svc, who, said):
    """One submission: the first receipt, a new job, a new approval for a job, or a refusal."""
    operation = said.get("operation") if isinstance(said, dict) else None
    if not isinstance(operation, str) or not 0 < len(operation) <= 128:
        raise Refuse("the request names no operation ID")
    scope, digest = who["scope"], canonical.digest(said)
    first = receipt(svc, scope, operation, digest)
    if first:
        return first
    try:
        content(said)
        covered = canonical.digest({"envelope": said["envelope"], "record": said["record"]})
        approval = approval_of(svc, who, said["envelope"], covered)
        known = seen(svc, who, said["envelope"]["job_id"], covered, approval)
        if known is None:
            ring(svc, said, covered)
        return store(svc, who, said, digest, covered, approval)
    except Forbid as answer:
        with svc.store.change() as tx:
            tx.event("submission refused", who["name"], operation=operation, answer=answer.body)
        raise
    except Refuse as answer:
        keep(svc, who, operation, digest, answer)
        raise


def receipt(svc, scope, operation, digest):
    with svc.store.read() as rows:
        return known_receipt(rows, scope, operation, digest)


def known_receipt(rows, scope, operation, digest):
    row = rows.one("SELECT * FROM receipts WHERE scope = %s AND operation = %s", scope, operation)
    if row is None:
        return None
    if row["digest"] != digest:
        raise Conflict("this operation ID was used for another request")
    if row["answer"]["class"] == "refused":
        body = dict(row["answer"])
        body.pop("class")
        raise Refuse(body.pop("reason"), **body)
    return row["answer"]


def keep(svc, who, operation, digest, answer):
    """A refusal is a receipt too. A second look at the same request changes nothing."""
    with svc.store.change() as tx:
        tx.event("submission refused", who["name"], operation=operation, answer=answer.body, why=answer.why)
        if known_receipt(tx, who["scope"], operation, digest) is None:
            tx.add("receipts", scope=who["scope"], operation=operation, digest=digest, answer=answer.body)


def approval_of(svc, who, envelope, covered):
    """The approval. A caller gets one text for every fault, or it would learn which jobs have one."""
    try:
        approval = svc.approval.approval(envelope["job_id"])
    except Refused as fault:
        wrong = [f"the approval service says: {fault}"]
    except (Silent, Stranger) as fault:
        log.info("approval: %s", fault)
        raise Again("the approval cannot be checked now") from fault
    else:
        askers = (who["name"], envelope["issuer_principal_ref"]["principal_id"])
        wrong = authority.approved(svc.clock.now(), {"digest": covered}, approval, *askers)
    if wrong:
        answer = Refuse(NOT_COVERED)
        answer.why = wrong[0]
        raise answer
    return approval


def seen(svc, who, job, covered, approval):
    with svc.store.read() as rows:
        return joins(rows, who, job, covered, approval)


def joins(rows, who, job, covered, approval):
    """What a submission means for a job that is already here.

    None when there is no such job, "known" when it brings nothing new and "approval" when
    it brings a new approval that the job may take.
    """
    row = rows.one("SELECT * FROM jobs WHERE job = %s", job)
    frozen = rows.run["recovering"]
    if row is None:
        if not frozen and rows.one("SELECT 1 FROM stops WHERE job = %s AND scope = %s", job, who["scope"]):
            raise Refuse("this job was stopped, and running it needs a new job", job=job)
        return None
    if row["scope"] != who["scope"]:
        raise Forbid("this caller may not submit this job")
    if row["digest"] != covered:
        raise Refuse("this job was accepted with another digest", job=job)
    if rows.one("SELECT 1 FROM approvals WHERE approval = %s", approval["approval"]):
        return "known"
    if row["ended"] or row["stop"]:
        raise Refuse("the job has ended, and running it again needs a new job", job=job)
    if rows.one("SELECT 1 FROM attempts WHERE job = %s AND state <> 'closed'", job):
        raise Refuse("an attempt of this job is still open", job=job)
    if not frozen and rows.one(
        "SELECT 1 FROM messages WHERE part = 'approval' AND call = 'approval' AND job = %s AND confirmed IS NULL", job
    ):
        raise Again("the service does not know yet which approval this job had at the recovery")
    return "approval"


def store(svc, who, said, digest, covered, approval):
    job, record = said["envelope"]["job_id"], said["record"]
    with svc.store.change() as tx:
        first = known_receipt(tx, who["scope"], said["operation"], digest)
        if first:
            return first
        known = joins(tx, who, job, covered, approval)
        if tx.run["recovering"]:
            # The comparison may still find that this job has already run.
            raise Unknown("the service compares its records after a recovery", job=job)
        answer = {"class": "accepted", "job": job, "operation": said["operation"]}
        if known is None:
            level = isolation.level(record["facts"])
            tx.add(
                "jobs", job=job, accepted=tx.number, scope=who["scope"], digest=covered, request=said,
                ring=record["ring"], level=level, waits=None if level else "the Foundry owner decides its isolation level",
            )
            tx.send("approval", "claim", job, {"job": job, "claimant": svc.name, "scope": who["scope"], "digest": covered}, job)
            tx.event("job accepted", who["name"], job, level=level, claimed=record.get("level"))
        else:
            answer |= {"known": True, "new_approval": known == "approval"}
        if known == "approval" and tx.one("SELECT request FROM jobs WHERE job = %s", job)["request"] is None:
            # A comparison knew only the claim. The caller brings the rest, under the same digest.
            tx.set("jobs", {"job": job}, request=said, ring=record["ring"], level=isolation.level(record["facts"]))
        if known != "known":
            tx.add("approvals", approval=approval["approval"], job=job, added=tx.number)
            tx.event("approval added", who["name"], job, approval=approval["approval"])
        tx.add("receipts", scope=who["scope"], operation=said["operation"], digest=digest, job=job, answer=answer)
        return answer


def claimed(svc, message, answer):
    """The approval service gave its single claim on the job, or somebody else has it."""
    with svc.store.change() as tx:
        job = tx.one("SELECT * FROM jobs WHERE job = %s", message["job"])
        if answer["held"] is True:
            tx.set("jobs", {"job": job["job"]}, claimed=True)
            tx.event("claim held", job=job["job"])
            if job["ended"]:  # it ended while the answer was on its way
                tx.send("approval", "record", job["job"], {"job": job["job"], "outcome": job["ended"]}, job["job"])
        elif not job["ended"]:
            tx.set("jobs", {"job": job["job"]}, ended="claimed elsewhere", waits=None)
            tx.event("claim refused", job=job["job"])
        return svc.confirm(tx, message, answer)

"""Notice a machine that was set back, before anything of its call is carried out.

Each call names two journal marks: the machine's newest one, and the one that the machine
believes the service has. A machine that was set back names an older one. A machine that only
missed an answer names an older one too, and finds the right one in its own journal.
"""

from .answers import Refuse, Unusable
from .records.mark import LOST


class Other(Refuse):
    """The service has another journal mark. It has done nothing with the call."""

    status, kind = 409, "other journal mark"


def admit(svc, machine, operation, marks, call):
    """Return when the call may be carried out. The machine's newest journal mark is on the disk then."""
    if operation == "journal" and call == {"lost": True}:
        svc.journals.keep(machine, None, LOST)  # only where there is none
    elif marks is None:
        raise Unusable("a call names two journal marks", field="marks")
    else:
        here = svc.journals.keep(machine, marks["known"], marks["newest"])
        if here != marks["known"]:
            raise Other("the service has another journal mark of this machine", journal=here)
    called(svc, machine)


def called(svc, machine):
    """The database shows from now on that this machine has called, so its journal mark must exist."""
    seen = (svc.mark.recovery, machine)
    if seen in svc.callers:
        return
    with svc.store.read() as rows:
        known = rows.one("SELECT called FROM machines WHERE machine = %s", machine)["called"]
    if not known:
        with svc.store.change() as tx:
            tx.set("machines", {"machine": machine}, called=True)
    svc.callers.add(seen)

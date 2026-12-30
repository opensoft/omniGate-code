"""The isolation level of a job, from its facts alone.

These are the rules that the Foundry owner approved in the shared rules, revision
020191d65ed8, "Isolation matches the risk of the job". A factory cannot change them.
"""

RIGHTS = {"user", "administrator"}
CODE = {"own", "approved package", "outside"}
PROTECTED = {"restricted", "patient", "secret"}
DATA = {"public", "released", "private"} | PROTECTED
NETWORK = {"none", "approved", "open"}


def level(facts):
    """1, 2 or 3. None when a fact is missing or no rule knows its value."""
    rights, code, data, network = (facts.get(k) for k in ("rights", "code", "data", "network"))
    if rights not in RIGHTS or code not in CODE or data not in DATA or network not in NETWORK or not facts.get("credentials"):
        return None
    if data in PROTECTED or network == "open":
        return 3
    if rights == "administrator":
        return 2 if code != "outside" and data == "public" else 3
    return 1


def data(facts, level):
    """The data class of a job. Level 1 rules out protected data, so there a missing one counts as private."""
    said = facts.get("data")
    return said if said in DATA else "private" if level == 1 else "restricted"


def networks(facts):
    """What an escape test has to cover. A missing fact needs every network that level 1 allows."""
    said = facts.get("network")
    return {said} if said in NETWORK else NETWORK - {"open"}


def missing(facts):
    known = {"rights": RIGHTS, "code": CODE, "data": DATA, "network": NETWORK}
    lacking = [name for name, values in known.items() if facts.get(name) not in values]
    return lacking + ([] if facts.get("credentials") else ["credentials"])

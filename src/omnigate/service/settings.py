"""Everything that differs between factories, and the limits that no factory may widen."""

from dataclasses import dataclass, field

from .formats import problem

MODE = "standalone-test"

# The most that a shared rule allows. A factory may ask for less.
MOST = {
    "offline_minutes": (60, "the offline limit of a standard job"),
    "evidence_days": (30, "the age of an escape test"),
    "update_days": (7, "the time that a security update may wait"),
    "choices": (3, "the refused choices of one permit"),
    "proof_seconds": (300, "the age of a host proof"),
}
USUAL = {
    "offline_minutes": 60, "evidence_days": 30, "update_days": 7, "choices": 3,
    "proof_seconds": 60, "health_seconds": 120, "permit_seconds": 600, "start_seconds": 300,
    "run_seconds": 3600, "alert_seconds": 900, "answer_milliseconds": 5000,
}
KEYS = {"signing_key", "signing-key", "private_key", "key"}


class NotStarted(Exception):
    """The service does not start. The message names the setting."""

    def __init__(self, setting, why):
        super().__init__(f"{setting}: {why}")
        self.setting = setting


@dataclass(frozen=True)
class Settings:
    run: str
    issuer: str
    state: str
    database: str
    listen: dict
    parts: dict
    launchers: dict
    executors: dict
    machines: dict
    profiles: list
    owner: str
    policy: str
    charge: dict
    limits: dict = field(default_factory=dict)
    pass_seconds: float = 1.0
    mode: str = MODE

    def fits(self, skill):
        """The profiles that may do this kind of work, in the factory's own order."""
        return [row["profile"] for row in self.profiles if skill in row["skills"]]


def load(given):
    """Check the settings as a whole before anything else happens."""
    if not isinstance(given, dict):
        raise NotStarted("settings", "they are not a JSON object")
    if given.get("mode") != MODE:
        raise NotStarted("mode", f"this version starts only as {MODE!r}, and not as {given.get('mode')!r}")
    supplied = sorted(KEYS & given.keys())
    if supplied:
        raise NotStarted(supplied[0], "the service makes its own signing key and takes none")
    wrong = problem("settings", given)
    if wrong:
        raise NotStarted(*wrong)
    limits = USUAL | given["limits"]
    for name, (most, what) in MOST.items():
        if limits[name] > most:
            raise NotStarted(f"limits.{name}", f"a shared rule allows at most {most} for {what}")
    names = [row["machine"] for row in given["machines"]]
    if len(set(names)) != len(names):
        raise NotStarted("machines", "one machine is named twice")
    for row in given["machines"]:
        for table in ("launchers", "executors"):
            if row["kind"] not in given[table]:
                raise NotStarted(f"{table}.{row['kind']}", "a machine is of this kind, and nothing is listed for it")
    if given["charge"]["work"][3] + given["charge"]["overhead"][3] != 1:
        raise NotStarted("charge", "one job takes exactly one place")
    return Settings(
        run=given["run"], issuer=given["issuer"], state=given["state"], database=given["database"],
        listen=given["listen"], parts=given["parts"], launchers=given["launchers"],
        executors=given["executors"], machines={row["machine"]: row["kind"] for row in given["machines"]},
        profiles=given["profiles"], owner=given["owner"], policy=given["policy"], charge=given["charge"],
        limits=limits, pass_seconds=given.get("pass_milliseconds", 1000) / 1000,
    )

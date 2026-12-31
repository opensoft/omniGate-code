"""Times are UTC text in whole seconds. A part of a second is always cut off.

Cutting off is the careful side: what ends at a second has ended when that second begins,
and what starts at a second has not started before it.
"""

from datetime import UTC, datetime, timedelta

FORM = "%Y-%m-%dT%H:%M:%SZ"

EARLY = 5  # seconds by which the clock of a machine may be ahead


def text(when):
    return when.astimezone(UTC).strftime(FORM)


def read(moment):
    return datetime.strptime(moment, FORM).replace(tzinfo=UTC)


def exact(when):
    """For the answers to a machine, which compares its own clock with this."""
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


def later(moment, seconds=0, days=0):
    return text(read(moment) + timedelta(seconds=seconds, days=days))


def age(moment, now):
    """Seconds between two moments. Negative when the first one is still to come."""
    return (read(now) - read(moment)).total_seconds()


class System:
    def now(self):
        return text(datetime.now(UTC))

    def exact(self):
        return exact(datetime.now(UTC))

"""Stop the service at every point of a job, start it again, and count one start at most."""

import pytest

from testkit.walk import check, walk
from testkit.world import World

scenario = pytest.mark.scenario
PUSH = {"push": True}


def points_of(server, stop):
    with World(server, PUSH) as w:
        _, points = walk(w, stop=stop)
        check(w)
        return points.passed


@scenario("The service restarts during a job")
@pytest.mark.parametrize("part", range(8))
@pytest.mark.parametrize("stop", [False, True], ids=["normal job", "stopped job"])
def test_a_stop_at_every_point(server, stop, part):
    """Every point is tried once. The parts only share the work between processes."""
    names = points_of(server, stop)
    assert len(names) > 30
    for number in range(1 + part, len(names) + 1, 8):
        with World(server, PUSH) as w:
            path, _ = walk(w, number, stop)
            check(w)
            state = w.status(path.job)["state"]
            assert state in (("stopped", "verified") if stop else ("verified",)), (number, names[number - 1], state)


@pytest.mark.parametrize("point", ["before the call launch", "after the call launch"])
def test_a_stop_beside_the_launch(world, point):
    """A launch that may have left never leaves again."""
    w = world(PUSH)
    path, points = walk(w, point)
    assert point in points.passed
    check(w)
    assert w.status(path.job)["state"] == "verified"

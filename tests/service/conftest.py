"""One PostgreSQL server for the run, and one empty database for each test."""

import pytest

from testkit.database import Server
from testkit.world import Combination, World


@pytest.fixture(scope="session")
def server():
    with Server() as running:
        yield running


@pytest.fixture
def database(server):
    name = server.create()
    yield name
    server.drop(name)


@pytest.fixture
def world(server):
    """One made-up factory with a running service. A test may ask for another plan itself."""
    yield from worlds(server, World)


@pytest.fixture
def combination(server):
    """The same for a combination test, with the real clock."""
    yield from worlds(server, Combination)


def worlds(server, kind):
    made = []

    def make(plan=None, **more):
        made.append(kind(server, plan, **more))
        return made[-1]

    yield make
    for one in made:
        one.close()

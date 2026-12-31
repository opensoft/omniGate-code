"""How the tests of this repository run under pytest.

A skipped test counts as failed. `--result-part FILE` writes what each test gave, and
`--broken NAME` runs the tests against one deliberately broken version.
"""

import json
import signal
from collections import Counter
from pathlib import Path

import pytest

from . import broken, database, outside, world


def pytest_addoption(parser):
    kit = parser.getgroup("testkit")
    kit.addoption("--broken", metavar="NAME", help="test this deliberately broken version")
    kit.addoption("--list-file", metavar="FILE", help="write the name of each collected test here")
    kit.addoption("--result-part", metavar="FILE", help="write the result of each test here")


def pytest_configure(config):
    # A run that is asked to end does what Ctrl+C does, so that no key and no database stays behind.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if config.getoption("--broken"):
        broken.apply(config.getoption("--broken"))
        outside.Outside.command = ["-m", "testkit.broken", config.getoption("--broken")]
    config.pluginmanager.register(Recorder(config), "testkit-recorder")


def total(counts):
    """The counts of several observers together: sums, and the highest of each `most`."""
    found, refused = Counter(), Counter()
    for one in counts:
        for name, value in one.items():
            if name == "refused":
                refused.update(value)
            elif name.startswith("most_"):
                found[name] = max(found[name], value)
            else:
                found[name] += value
    return dict(sorted(found.items())) | {"refused": dict(sorted(refused.items()))}


class Recorder:
    def __init__(self, config):
        self.list_file = config.getoption("--list-file")
        self.part = config.getoption("--result-part")
        self.tests, self.skipped = {}, []

    def pytest_collection_finish(self, session):
        if self.list_file:
            Path(self.list_file).write_text(json.dumps([item.nodeid for item in session.items]))

    @pytest.hookimpl(tryfirst=True)
    def pytest_collectreport(self, report):
        if report.skipped:
            self.skipped.append(report.nodeid)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = (yield).get_result()
        if report.skipped or hasattr(report, "wasxfail"):
            report.__dict__.pop("wasxfail", None)
            report.outcome = "failed"
            report.longrepr = f"{item.nodeid} is required, and it was skipped or expected to fail"
        row = self.tests.setdefault(item.nodeid, {
            "id": item.nodeid, "status": "no result", "why": None,
            "scenarios": [name for mark in item.iter_markers("scenario") for name in mark.args],
        })
        if report.failed:
            row["status"] = "failed"
            row["why"] = row["why"] or f"{report.when}: {call.excinfo.type.__name__ if call.excinfo else 'skipped'}"
        elif report.when == "teardown" and row["status"] == "no result":
            row["status"] = "passed"

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session, exitstatus):
        if self.skipped and exitstatus in (0, pytest.ExitCode.NO_TESTS_COLLECTED):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        if self.part:
            left = [str(path) for path in [*database.MADE, *world.MADE] if path.exists()]
            Path(self.part).write_text(json.dumps({
                "tests": list(self.tests.values()), "skipped": self.skipped,
                "counts": total(world.COUNTS), "left": left,
                "programs": database.running() + sum(program.poll() is None for program in outside.PROGRAMS),
            }))

    def pytest_terminal_summary(self, terminalreporter):
        for name in self.skipped:
            terminalreporter.write_line(f"FAILED {name}: required tests were skipped", red=True)

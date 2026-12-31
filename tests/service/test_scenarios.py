"""Every ratified scenario has a test, and a test that gives no result fails the whole run."""

import textwrap

import pytest

from testkit import coverage
from testkit.run import run

scenario = pytest.mark.scenario


def test_every_scenario_has_a_test():
    without = [s["name"] for r in coverage.listed()["requirements"] for s in r["scenarios"] if not s["tests"]]
    assert without == []


def test_the_list_and_the_tests_agree():
    """After a change: `python -m testkit.coverage SPEC CHANGE` writes the list again."""
    listed = {s["name"]: s["tests"] for r in coverage.listed()["requirements"] for s in r["scenarios"]}
    assert coverage.marked() == listed


def test_the_list_holds_the_whole_ratified_specification():
    found = coverage.listed()
    names = coverage.names(found)
    assert (len(found["requirements"]), len(names), len(set(names))) == (43, 198, 198)


SPEC = "## Requirements\n### Requirement: A\n#### Scenario: a\n### Requirement: B\n#### Scenario: b\n"


def test_a_change_is_read_on_top_of_the_specification():
    change = (
        "## RENAMED Requirements\n- FROM: `### Requirement: A`\n- TO: `### Requirement: C`\n"
        "## MODIFIED Requirements\n### Requirement: C\n#### Scenario: c\n#### Scenario: a\n"
        "## ADDED Requirements\n### Requirement: D\n#### Scenario: d\n"
    )
    found = coverage.changed(coverage.read(SPEC), change)
    assert [(r["name"], r["scenarios"]) for r in found] == [("C", ["c", "a"]), ("B", ["b"]), ("D", ["d"])]


@pytest.mark.parametrize("change", [
    "", "## REMOVED Requirements\n### Requirement: A\n", "## MODIFIED Requirements\n### Requirement: E\n#### Scenario: e\n",
    "## RENAMED Requirements\n- FROM: `### Requirement: E`\n- TO: `### Requirement: F`\n",
])
def test_a_change_that_cannot_be_read_is_refused(change):
    with pytest.raises(ValueError):
        coverage.changed(coverage.read(SPEC), change)


GOOD = """
    @pytest.mark.scenario("one")
    def test_good():
        pass
"""
BAD = {
    "a skipped test": """
        @pytest.mark.skip
        def test_bad():
            pass
    """,
    "a skip during the test": """
        def test_bad():
            pytest.skip("not today")
    """,
    "an expected failure": """
        @pytest.mark.xfail
        def test_bad():
            assert False
    """,
    "a file that skips itself": """
        pytest.importorskip("no_such_module_anywhere")
    """,
    "a process that ends early": """
        def test_bad():
            import os
            os._exit(0)
    """,
    "a file that cannot be read": """
        def test_bad(:
    """,
}


@pytest.fixture
def suite(tmp_path):
    (tmp_path / "conftest.py").write_text('pytest_plugins = ["testkit.plugin"]\n')
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    scenario(*names): x\n")

    def judge(**files):
        for name, text in files.items():
            (tmp_path / f"test_{name}.py").write_text("import pytest\n" + textwrap.dedent(text))
        return run([str(tmp_path)], 2, required=["one"], say=lambda said: None, root=tmp_path)

    return judge


def test_a_complete_run_passes(suite):
    result = suite(good=GOOD)
    assert result["status"] == "passed" and result["tests"] == {"collected": 1, "passed": 1, "failed": 0, "no result": 0}


@scenario("A required test is skipped")
@pytest.mark.parametrize("name", BAD)
def test_a_test_without_a_result_fails_the_run(suite, name):
    result = suite(good=GOOD, bad=BAD[name])
    assert result["status"] == "failed"
    if name == "a process that ends early":
        assert result["tests"]["no result"] >= 1
        assert [row["why"] for row in result["checks"] if row["status"] == "no result"] [-1:] == ["its process ended early"]


def test_a_scenario_that_nothing_shows_fails_the_run(suite):
    result = suite(good=GOOD.replace('"one"', '"two"'))
    assert result["status"] == "failed" and result["scenarios"]["missing"] == ["one"]


def test_no_tests_at_all_fail_the_run(suite):
    assert suite()["status"] == "failed"

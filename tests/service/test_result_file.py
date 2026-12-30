"""One result file for each run says what was tested, what came out and what is left."""

import re

from testkit import run
from testkit.plugin import total

DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


def test_a_result_says_everything_that_a_receipt_needs(monkeypatch):
    here = str(run.ROOT / "tests" / "service" / "test_launch.py") + "::test_a_second_delivery_starts_nothing"
    monkeypatch.setattr(run.coverage, "names", lambda found: ["A launcher delivers twice"])
    real = run.run
    monkeypatch.setattr(run, "run", lambda paths, parts, **more: real([here], 1, **more))
    result = run.everything(say=print)
    assert result["status"] == "passed" and result["mode"] == "standalone-test"
    assert result["counts"]["starts"] == 1 and result["counts"]["most_starts_of_one_job"] == 1
    assert result["cleanup"] == {"result": "removed", "left": []}
    assert result["started"] <= result["finished"]
    assert set(result["digests"]) == {"service", "steps", "settings", "scenarios"}
    assert all(DIGEST.fullmatch(value) for value in result["digests"].values())
    (check,) = result["checks"]
    assert check["status"] == "passed" and check["scenarios"] == ["A launcher delivers twice"]
    assert result["environment"]["postgresql"] and result["source"]["repository"] == "opensoft/omniGate-code"


def test_the_digest_of_the_steps_follows_every_change(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "ROOT", tmp_path)
    (tmp_path / "steps").mkdir()
    file = tmp_path / "steps" / "test_x.py"
    file.write_text("assert True")
    first = run.digest("steps")
    assert run.digest("steps") == first
    file.write_text("assert 1")
    assert run.digest("steps") != first
    file.rename(tmp_path / "steps" / "test_y.py")
    assert run.digest("steps") != first


def test_the_counts_of_several_observers():
    one = {"starts": 2, "most_starts_of_one_job": 1, "refused": {"a": 1}}
    two = {"starts": 3, "most_starts_of_one_job": 2, "refused": {"a": 1, "b": 4}}
    assert total([one, two]) == {"starts": 5, "most_starts_of_one_job": 2, "refused": {"a": 2, "b": 4}}

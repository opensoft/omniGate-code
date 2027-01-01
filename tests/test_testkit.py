"""The test kit of the ring rules says what it tested, and it can fail."""

import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from omnigate.rings import corpus, loader
from testkit import rings as kit

ROOT = Path(__file__).resolve().parents[1]
INDEX = {f"{row['case']}/{row['variant']}": row for row in json.loads((kit.DATA / "cases/index.json").read_bytes())["cases"]}


@pytest.fixture(scope="module")
def result():
    return kit.result()


def test_the_result_names_every_example_and_its_digests(result):
    assert result["status"] == "passed"
    assert result["format"] == kit.RESULT
    assert result["tests"] == {"group": "ring-rules", "contract_version": "candidate.1", "collected": 90, "passed": 90, "failed": 0}
    assert len({row["id"].split("/")[0] for row in result["checks"]}) == 40
    assert {row["id"] for row in result["checks"]} == set(INDEX)
    for row in result["checks"]:
        assert row["readers"] == {"python": "passed", "javascript": "passed"}
        assert row["input_sha256"] == INDEX[row["id"]]["input_sha256"]
        assert row["expected_sha256"] == INDEX[row["id"]]["expected_sha256"]


def test_every_example_uses_the_contract_version_that_the_result_names(result):
    files = sorted((kit.DATA / "cases").glob("*/*.json"))
    assert len(files) == 180
    assert {json.loads(file.read_bytes())["schema_version"] for file in files} == {result["tests"]["contract_version"]}


def test_every_broken_version_is_noticed_and_has_its_own_digest(result):
    faults = result["broken_versions"]
    assert [fault["name"] for fault in faults] == list(kit.BROKEN)
    assert all(fault["noticed"] for fault in faults)
    assert len({fault["package_sha256"] for fault in faults} | {result["tested"]["package_sha256"]}) == len(faults) + 1
    table = (ROOT / "testkit/README.md").read_text()
    for name, fault in kit.BROKEN.items():
        assert re.search(rf"\| `{name}` \|.*\| `{fault.case}` \|", table), name


def test_a_broken_version_that_nobody_notices_fails_the_result(monkeypatch):
    harmless = kit.Broken("changes nothing", "rings/availability.py", "if any(x + y > z for", "if any(x + y > z  for", "python", "C05/constrain")
    monkeypatch.setattr(kit, "BROKEN", {"harmless": harmless})
    found = kit.result()
    assert found["tests"]["failed"] == 0
    assert not found["broken_versions"][0]["noticed"]
    assert found["status"] == "failed"


def test_a_broken_version_that_no_longer_fits_stops_the_run(monkeypatch):
    gone = kit.Broken("is gone", "rings/availability.py", "no such line", "", "python", "C05/constrain")
    monkeypatch.setattr(kit, "BROKEN", {"gone": gone})
    with pytest.raises(SystemExit, match="no longer fits"):
        kit.broken("gone")


@pytest.mark.parametrize("dropped", [False, True])
def test_a_changed_or_dropped_example_does_not_pass_unseen(dropped, monkeypatch, tmp_path):
    data = tmp_path / "data"
    shutil.copytree(kit.DATA, data)
    path = data / "cases/R12/transfer.expected.json"
    if dropped:
        index = json.loads((data / "cases/index.json").read_text())
        index["cases"] = [row for row in index["cases"] if (row["case"], row["variant"]) != ("R12", "transfer")]
        (data / "cases/index.json").write_text(json.dumps(index))
        path.unlink()
        (data / "cases/R12/transfer.input.json").unlink()
    else:
        path.write_text(path.read_text().replace('"allow"', '"deny"', 1))
    for module in (kit, corpus, loader):
        monkeypatch.setattr(module, "DATA", data)
    monkeypatch.setattr(kit, "BROKEN", {})
    found = kit.result()
    if dropped:  # the shared minimum list is outside the release and still names it
        assert "R12/transfer" not in {row["id"] for row in found["checks"]}
        assert len(found["checks"]) == 89
        with pytest.raises(kit.ring_rules.Difference, match="coverage mismatch"):
            kit.ring_rules.evaluate(both=False)
    else:
        assert found["status"] == "failed"
        assert found["why"] == "digest"
        assert found["tests"]["contract_version"] is None


def test_the_digest_can_be_checked_without_the_kit(result):
    said = subprocess.run(
        "find * -type f ! -path '*__pycache__*' | LC_ALL=C sort | xargs sha256sum | sha256sum",
        shell=True, cwd=ROOT / "src/omnigate", capture_output=True, text=True, check=True,
    )
    assert said.stdout.split()[0] == kit.digest(ROOT / "src/omnigate") == result["tested"]["package_sha256"]


def test_the_record_names_the_commit_the_cases_and_the_broken_versions(monkeypatch):
    answers = {"rev-parse": "c" * 40 + "\n", "status": "", "ls-tree": "100644 blob b\tb\0" + "100644 blob a\ta\0"}
    monkeypatch.setattr(kit, "git", lambda *words: answers[words[0]])
    made = kit.record()
    assert made["commit"] == "c" * 40
    assert made["offers_service"] is True
    assert made["tree_sha256"] == kit.sha256(b"100644 blob a\ta\n100644 blob b\tb\n").hexdigest()
    [group] = made["groups"]
    assert (group["name"], group["contract_version"]) == ("ring-rules", "candidate.1")
    assert {case["id"] for case in group["cases"]} == set(INDEX)
    assert [fault["name"] for fault in group["broken_versions"]] == list(kit.BROKEN)
    answers["status"] = " M README.md\n"
    with pytest.raises(SystemExit, match="unchanged git checkout"):
        kit.record()


def test_a_missing_program_does_not_hide_the_result(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    found = kit.result()
    assert found["source"] == {"repository": kit.REPOSITORY, "commit": None, "changed": None}
    assert found["environment"]["node"] is None
    assert found["status"] == "failed"
    assert {row["readers"]["javascript"] for row in found["checks"]} == {"failed: independent reader unavailable"}
    with pytest.raises(SystemExit, match="unchanged git checkout"):
        kit.record()


def test_the_command_prints_what_it_found(result, monkeypatch, capsys):
    for status, code in (("passed", 0), ("failed", 1)):
        monkeypatch.setattr(kit, "result", lambda: result | {"status": status})
        monkeypatch.setattr("sys.argv", ["testkit.rings", "--result"])
        assert kit.main() == code
        assert json.loads(capsys.readouterr().out)["status"] == status


def test_the_changes_describe_this_version():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    first = re.search(r"^## (.+)$", (ROOT / "CHANGELOG.md").read_text(), re.M)[1]
    assert first == ("Not released yet" if ".dev" in version else version)
    assert version == kit.tested()["version"]

# Adapted for omniGate-code. See provenance.json.
import os
import subprocess
import sys
from copy import deepcopy

import pytest

from omnigate.rings.compare import Difference, compare
from omnigate.rings.corpus import collect


def test_comparison_is_sensitive():
    _data, expected = next(collect("C05"))
    for bad in ["result", "remove", "charge", "field"]:
        observed = deepcopy(expected)
        observed["kind"] = "report"
        step = observed["steps"][0]
        if bad == "result":
            step["accepted_results"] = 1
        elif bad == "remove":
            observed["steps"].pop()
        elif bad == "field":
            step["unexpected"] = "private marker"
        else:
            step["device"][0] += 1
        with pytest.raises(Difference) as error:
            compare(expected, observed)
        assert "private marker" not in str(error.value)


def test_exit_codes():
    for args, code in [
        (["--case", "C05", "--compare"], 0),
        (["--case", "missing"], 1),
        ([], 2),
    ]:
        assert (
            subprocess.run([sys.executable, "-m", "omnigate.rings", *args], check=False).returncode
            == code
        )
    assert (
        subprocess.run(
            [sys.executable, "-m", "omnigate.rings", "--case", "C05", "--compare"],
            env=dict(os.environ, PATH=""),
            check=False,
        ).returncode
        == 2
    )

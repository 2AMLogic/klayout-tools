"""Real cocotb + Verilator smoke run of `testbench.runs` (issue #11696).

Stages the checked-in worked example (an 8-bit counter built with
`--x-initial unique`, two testcases x three `+verilator+seed` values) and
checks the process boundary the stubbed tier cannot: six fresh simulator
processes, each receiving exactly its own plusargs, against one runner
build. Nothing here depends on the randomised power-up values being
distinct -- the committed tests are deterministic once reset.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB
from klayout_tools import functional_verification as fv
from klayout_tools.functional_verification import run_functional_verification

EXAMPLE_DIR = (
    Path(__file__).resolve().parent.parent
    / "examples"
    / "functional-verification"
    / "run-matrix"
)
HAVE_VERILATOR = shutil.which("verilator") is not None
needs_verilator = pytest.mark.skipif(
    not HAVE_VERILATOR, reason="verilator is not installed on this machine"
)

_PROBE_MODULE = """\
import json
import os

import cocotb

import test_counter

test_counts_from_zero_after_reset = test_counter.test_counts_from_zero_after_reset
test_wraps_at_255 = test_counter.test_wraps_at_255

with open(os.environ["KLT_RUN_PROBE"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"pid": os.getpid(), "plusargs": cocotb.plusargs}) + "\\n")
"""


def _stage(tmp_path: Path) -> Path:
    for entry in EXAMPLE_DIR.iterdir():
        shutil.copy(entry, tmp_path / entry.name)
    return tmp_path / "request.json"


@SKIP_NO_COCOTB
@needs_verilator
def test_real_verilator_matrix_runs_six_processes_on_one_build(tmp_path, monkeypatch):
    request_path = _stage(tmp_path)
    runs = json.loads(request_path.read_text())["testbench"]["runs"]

    committed = run_functional_verification(str(request_path))
    assert committed["status"] == "pass", committed["tests"]
    assert [
        (r["testcase"], r["plusargs"]) for r in committed["environment"]["runs"]
    ] == [(r["testcase"], r["plusargs"]) for r in runs]

    (tmp_path / "test_counter_probe.py").write_text(_PROBE_MODULE, encoding="utf-8")
    record = tmp_path / "processes.jsonl"
    doc = json.loads(request_path.read_text())
    doc["testbench"]["module"] = "test_counter_probe"
    doc["env"] = {"KLT_RUN_PROBE": str(record)}
    request_path.write_text(json.dumps(doc), encoding="utf-8")
    builds: list[int] = []
    real_build = fv._run_build

    def counting_build(*args, **kwargs):
        builds.append(1)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(fv, "_run_build", counting_build)

    report = run_functional_verification(str(request_path))

    assert builds == [1]
    assert report["status"] == "pass", report["tests"]
    assert report["test_count"] == 6
    launched = [json.loads(line) for line in record.read_text().splitlines()]
    assert len(launched) == 6
    assert len({entry["pid"] for entry in launched}) == 6
    assert [entry["plusargs"] for entry in launched] == [
        {"verilator+rand+reset+2": True, f"verilator+seed+{seed}": True}
        for seed in (1, 2, 3, 1, 2, 3)
    ]

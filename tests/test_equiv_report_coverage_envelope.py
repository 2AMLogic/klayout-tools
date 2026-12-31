"""The ``klt equiv`` report's ``coverage`` block and ``source_hashes`` in the
envelope (issue #11252).

The parsers behind them are ``tests/test_equiv_report_coverage.py``. These
tests pin the envelope: how both engines fill the block without Yosys
(a canned stage-1 log, a killed stage 1), what the real engine reports on
each route to ``"equivalent"`` -- stage 1 alone, the transition check, the
combinational miter -- that a resumed run carries the same coverage as the
uninterrupted one, that changing one source changes only that file's
``sha256``, and the ``--check``/``--rerun`` behaviour against a report
committed before the fields existed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import equiv
from klayout_tools._digest import sha256_file
from klayout_tools.equiv import check_equiv_report, rerun_equiv_report, run_equiv
from klayout_tools.equiv_rerun import (
    RERUN_TOLERATED_ABSENT_PATHS,
    tolerated_absent_paths,
)
from test_equiv_report_coverage import _NETLIST, _PROVEN_LOG
from test_equiv_transition import (
    _DFF_GOLD,
    _RENAMED_POISON_GATE,
    _RENAMED_POISON_GOLD,
    _request,
)

HAVE_YOSYS = shutil.which("yosys") is not None

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_STAGE1_SCRIPT = "equiv_seq_stage1.ys"
_EQUIV_SCRIPT = "equiv.ys"

# --------------------------------------------------------------------------- #
# The envelope, without Yosys: the wiring of both engines
# --------------------------------------------------------------------------- #


@pytest.fixture
def mocked_yosys(monkeypatch):
    """Resolve the bare ``yosys`` name without consulting ``PATH`` and answer
    its ``-V`` probe from canned data, so a run whose ``subprocess.run`` a
    test replaces spawns nothing at all."""

    real_which = shutil.which

    def fake_which(cmd, *args, **kwargs):
        return cmd if cmd == "yosys" else real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", fake_which)


def _request_path(tmp_path: Path, engine: str | None = None, **sources: str) -> str:
    """A request over ``gold.v``/``gate.v`` (``_DFF_GOLD`` unless given),
    as a path ``run_equiv`` loads like any other request file."""
    (tmp_path / "gold.v").write_text(sources.get("gold", _DFF_GOLD), encoding="utf-8")
    (tmp_path / "gate.v").write_text(sources.get("gate", _DFF_GOLD), encoding="utf-8")
    request: dict = {
        "gold": {"top": "top", "sources": ["gold.v"]},
        "gate": {"top": "top", "sources": ["gate.v"]},
    }
    if engine is not None:
        request["engine"] = engine
    return _write_request(tmp_path / "r.json", request)


def _run_with_fake_yosys(
    monkeypatch, tmp_path: Path, engine: str, answers: dict
) -> dict:
    """``run_equiv`` with every ``yosys -s`` script answered from
    ``answers`` (by script file name). The fake writes the stage's netlist
    the way the real engine's script does, so ``coverage.output_bits`` has
    something to read."""

    def fake_run(cmd, **kwargs):
        if cmd == ["yosys", "-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        assert cmd[:2] == ["yosys", "-s"], cmd
        name = Path(cmd[2]).name
        if name in (_STAGE1_SCRIPT, _EQUIV_SCRIPT):
            Path(cmd[2]).with_name(
                "equiv_seq_netlist.v" if name == _STAGE1_SCRIPT else "equiv_netlist.v"
            ).write_text(_NETLIST, encoding="utf-8")
        return fake_completed(stdout=answers[name])

    monkeypatch.setattr(equiv.subprocess, "run", fake_run)
    return run_equiv(_request_path(tmp_path, engine))


_COMBINATIONAL_SUCCESS = "SAT proof finished - no model found: SUCCESS!\n"
_OUTPUT_BITS = {
    "count": 6,
    "ports": [
        {"name": "bus", "width": 4},
        {"name": "y", "width": 1},
        {"name": "z", "width": 1},
    ],
}


def test_sequential_envelope_carries_stage_one_coverage(
    mocked_yosys, monkeypatch, tmp_path
):
    report = _run_with_fake_yosys(
        monkeypatch, tmp_path, "yosys-sequential", {_STAGE1_SCRIPT: _PROVEN_LOG}
    )

    assert report["status"] == "equivalent"
    assert report["coverage"] == {
        "output_bits": _OUTPUT_BITS,
        "equiv_cells": {"total": 8, "proven": 8, "unproven": 0},
        "registers": {"gold": 2, "gate": 2, "compared": 2, "names": ["cnt", "q"]},
    }


def test_combinational_envelope_states_output_bits_and_null_stage_one_values(
    mocked_yosys, monkeypatch, tmp_path
):
    report = _run_with_fake_yosys(
        monkeypatch, tmp_path, "yosys", {_EQUIV_SCRIPT: _COMBINATIONAL_SUCCESS}
    )

    assert report["status"] == "equivalent"
    # The miter asserts on every output bit; this engine has no `$equiv`
    # cells and compares no registers, which is `null`, not `0`.
    assert report["coverage"] == {
        "output_bits": _OUTPUT_BITS,
        "equiv_cells": None,
        "registers": None,
    }


def test_stage_one_timeout_leaves_stage_one_coverage_null(
    mocked_yosys, monkeypatch, tmp_path
):
    def fake_run(cmd, **kwargs):
        if cmd == ["yosys", "-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))

    monkeypatch.setattr(equiv.subprocess, "run", fake_run)
    request = _request_path(tmp_path, "yosys-sequential")

    report = run_equiv(request)

    assert report["diagnostics"][0]["code"] == "process_timeout"
    # No netlist, no `equiv_status` tally, no `clk2fflogic` list: the killed
    # stage established nothing, and the report says so.
    assert report["coverage"] == {
        "output_bits": None,
        "equiv_cells": None,
        "registers": None,
    }


def test_report_carries_a_hash_per_source_file_of_each_side(
    mocked_yosys, monkeypatch, tmp_path
):
    _request_path(tmp_path, "yosys", gate=_DFF_GOLD + "// gate\n")
    (tmp_path / "extra.v").write_text("module unused();\nendmodule\n", encoding="utf-8")

    def fake_run(cmd, **kwargs):
        if cmd == ["yosys", "-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        return fake_completed(stdout=_COMBINATIONAL_SUCCESS)

    monkeypatch.setattr(equiv.subprocess, "run", fake_run)
    request = _write_request(
        tmp_path / "r.json",
        {
            "gold": {"top": "top", "sources": ["gold.v", "extra.v"]},
            "gate": {"top": "top", "sources": ["gate.v"]},
        },
    )

    report = run_equiv(request)

    block = report["provenance"]["input"]
    assert list(block) == ["content_hash", "role", "source_hashes"]
    assert block["source_hashes"] == {
        "gold": [
            {
                "path": str(tmp_path / "gold.v"),
                "sha256": sha256_file(str(tmp_path / "gold.v")),
            },
            {
                "path": str(tmp_path / "extra.v"),
                "sha256": sha256_file(str(tmp_path / "extra.v")),
            },
        ],
        "gate": [
            {
                "path": str(tmp_path / "gate.v"),
                "sha256": sha256_file(str(tmp_path / "gate.v")),
            }
        ],
    }
    # The per-file entries are the frozen combined recipe's inputs, in
    # request order; they do not change that recipe's value.
    assert block["content_hash"] == equiv._equiv_input_hash(
        report["gold"], report["gate"]
    )
    assert block["content_hash"].startswith("sha256:")


def _write_request(path: Path, request: dict) -> str:
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


# --------------------------------------------------------------------------- #
# Real Yosys: each route to "equivalent", resume, and a changed source
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_stage_one_alone_reports_what_it_proved(tmp_path):
    report = run_equiv(_request(tmp_path, _DFF_GOLD, _DFF_GOLD))

    assert report["status"] == "equivalent"
    assert report["transition_check"] is None
    assert report["coverage"] == {
        "output_bits": {"count": 1, "ports": [{"name": "q", "width": 1}]},
        "equiv_cells": {"total": 1, "proven": 1, "unproven": 0},
        "registers": {"gold": 1, "gate": 1, "compared": 1, "names": ["q"]},
    }
    gold, gate = report["gold"]["sources"][0], report["gate"]["sources"][0]
    assert report["provenance"]["input"]["source_hashes"] == {
        "gold": [{"path": gold, "sha256": sha256_file(gold)}],
        "gate": [{"path": gate, "sha256": sha256_file(gate)}],
    }


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_transition_proven_report_keeps_stage_one_coverage_and_agrees_with_the_check(
    tmp_path,
):
    """Stage 1 could not prove this pair: its refinement blacklisted the
    poisoned ``n1`` cut point, the ``state`` alias and -- since its proof
    depends on ``n1`` -- the ``state_r`` register itself, so its final pass
    paired only the ``y`` port and proved nothing. The transition check then
    mapped both registers and proved. The report carries both halves, each
    true to its own proof: what stage 1 compared and left open (which is
    exactly the audit trail of the register it dropped), and what the check
    proved -- and they agree on the output bits."""
    report = run_equiv(_request(tmp_path, _RENAMED_POISON_GOLD, _RENAMED_POISON_GATE))

    assert report["status"] == "equivalent"
    check = report["transition_check"]
    assert check["status"] == "proven"
    coverage_ = report["coverage"]
    assert coverage_["equiv_cells"] == {"total": 1, "proven": 0, "unproven": 1}
    assert coverage_["registers"] == {
        "gold": 2,
        "gate": 2,
        "compared": 1,
        "names": ["y"],
    }
    assert check["registers"] == {"gold": 2, "gate": 2, "mapped": 2}
    assert coverage_["output_bits"] == {
        "count": 1,
        "ports": [{"name": "y", "width": 1}],
    }
    assert coverage_["output_bits"]["count"] == check["compared"]["output_bits"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_combinational_miter_report_states_output_bits_only(tmp_path):
    rtl = (
        "module top(input a, input b, output y, output [1:0] s);\n"
        "  assign y = a & b;\n  assign s = {a | b, a ^ b};\nendmodule\n"
    )
    request = _request_path(tmp_path, "yosys", gold=rtl, gate=rtl)

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["engine"] == "yosys"
    assert report["coverage"] == {
        "output_bits": {
            "count": 3,
            "ports": [{"name": "s", "width": 2}, {"name": "y", "width": 1}],
        },
        "equiv_cells": None,
        "registers": None,
    }


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_resumed_all_proven_run_carries_the_control_runs_coverage(
    tmp_path, monkeypatch
):
    request = _request(tmp_path, _DFF_GOLD, _DFF_GOLD)
    control = run_equiv(request)

    def refuse(script_path, timeout_s, binary="yosys"):
        raise AssertionError("a resumed all_proven run must not run Yosys")

    monkeypatch.setattr(equiv.equiv_sequential, "_run_yosys_subprocess", refuse)
    resumed = run_equiv(request, resume=True)

    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["coverage"] == control["coverage"]
    assert resumed["provenance"]["input"] == control["provenance"]["input"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_resumed_stage_two_run_carries_the_control_runs_coverage(tmp_path):
    """Stage 1 leaves cells unproven and the committed record is
    ``unproven_cells``; the resumed run re-enters at the transition check
    with the adopted stage-1 log, so its coverage matches the control."""
    request = _request(tmp_path, _RENAMED_POISON_GOLD, _RENAMED_POISON_GATE)
    control = run_equiv(request)

    resumed = run_equiv(request, resume=True)

    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["coverage"] == control["coverage"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_changing_one_gate_source_changes_only_that_entry(tmp_path):
    request = _request(tmp_path, _DFF_GOLD, _DFF_GOLD)
    before = run_equiv(request)

    (tmp_path / "gate.v").write_text(_DFF_GOLD + "\n// a comment\n", encoding="utf-8")
    after = run_equiv(request)

    old, new = before["provenance"]["input"], after["provenance"]["input"]
    assert new["source_hashes"]["gold"] == old["source_hashes"]["gold"]
    assert (
        new["source_hashes"]["gate"][0]["path"]
        == old["source_hashes"]["gate"][0]["path"]
    )
    assert (
        new["source_hashes"]["gate"][0]["sha256"]
        != old["source_hashes"]["gate"][0]["sha256"]
    )
    assert new["content_hash"] != old["content_hash"]
    # The combined digest moved too: the per-file entries are a breakdown of
    # it, not a second, looser pin.
    assert new["content_hash"] == equiv._equiv_input_hash(after["gold"], after["gate"])


# --------------------------------------------------------------------------- #
# --check / --rerun against reports that predate the new fields
# --------------------------------------------------------------------------- #


def test_tolerated_absent_paths_are_exactly_the_fields_a_report_lacks():
    pins = {"source_hashes": {}, "aux_hashes": {}}
    carried = {"coverage": {}, "provenance": {"input": pins}}
    assert tolerated_absent_paths(carried) == frozenset()
    assert tolerated_absent_paths({}) == frozenset(RERUN_TOLERATED_ABSENT_PATHS)
    only_coverage = {"coverage": {}, "provenance": {"input": {}}}
    assert tolerated_absent_paths(only_coverage) == frozenset(
        {("provenance", "input", key) for key in ("source_hashes", "aux_hashes")}
    )


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_check_still_accepts_a_report_committed_without_the_new_fields(tmp_path):
    request = _request(tmp_path, _DFF_GOLD, _DFF_GOLD)
    report = run_equiv(request)
    legacy = _stripped(report)
    assert "coverage" not in legacy
    assert "source_hashes" not in legacy["provenance"]["input"]
    committed = _commit(tmp_path, legacy, "legacy.json")

    result = check_equiv_report(committed, request)

    assert result["status"] == "match"
    assert result["checks"][0]["field"] == "provenance.input.content_hash"


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_rerun_against_a_report_without_the_new_fields_is_a_match(tmp_path):
    """Decided (issue #11252): the fresh report's ``coverage`` and
    ``source_hashes`` are not a changed verdict against a report that never
    carried them -- the rule ``klt lvs --rerun`` applies to fields it grew."""
    request = _request(tmp_path, _DFF_GOLD, _DFF_GOLD)
    run_equiv(request)
    committed = _commit(tmp_path, _stripped(run_equiv(request)), "legacy.json")

    result = rerun_equiv_report(committed, request)

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["coverage"]["equiv_cells"]["proven"] == 1
    assert result["fresh"]["provenance"]["input"]["source_hashes"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_rerun_names_a_changed_source_once_the_report_carries_the_new_fields(tmp_path):
    request = _request(tmp_path, _DFF_GOLD, _DFF_GOLD)
    committed = _commit(tmp_path, run_equiv(request), "report.json")

    (tmp_path / "gate.v").write_text(_DFF_GOLD + "\n// a comment\n", encoding="utf-8")
    result = rerun_equiv_report(committed, request)

    assert result["status"] == "drifted"
    fields = {entry["field"] for entry in result["drift"]}
    assert "provenance.input.content_hash" in fields
    assert "provenance.input.source_hashes.gate.0.sha256" in fields
    # Nothing else about the evidence moved.
    assert not {field for field in fields if field.startswith("coverage.")}
    assert "provenance.input.source_hashes.gold.0.sha256" not in fields


def _stripped(report: dict) -> dict:
    """``report`` as a build before #11252 wrote it: no ``coverage`` block,
    no ``provenance.input.source_hashes``."""
    legacy = json.loads(json.dumps(report))
    del legacy["coverage"]
    del legacy["provenance"]["input"]["source_hashes"]
    return legacy


def _commit(tmp_path: Path, report: dict, name: str) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)

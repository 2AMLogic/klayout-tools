"""``klt equiv --check`` when the elaboration pin cannot be recomputed (#12009).

Nothing was compared, so that is ``unverifiable`` (exit ``4``), not ``drifted``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import equiv_elaboration, equiv_report, equiv_yosys
from klayout_tools.cli import main
from klayout_tools.equiv import check_equiv_report, run_equiv
from test_equiv_fsm_encoding import _COUNTER_RTL, _RING_RTL
from test_equiv_fsm_encoding_soundness_yosys import _replace_file, _report

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

_PIN = "provenance.input.elaboration_hash"


def _mapped_report(tmp_path, *, declaring: bool = False, **changes):
    """A committed mapped report, whose gate reads ``impl.vh``, and its
    request. ``changes`` overwrite top-level report fields."""
    include = tmp_path / "impl.vh"
    include.write_text(_RING_RTL, encoding="utf-8")
    report = _report(tmp_path, _COUNTER_RTL, '`include "impl.vh"\n')
    request = tmp_path / "request.json"
    if declaring:
        (tmp_path / "bb.v").write_text(
            "(* blackbox *) module mac(input a); endmodule\n", encoding="utf-8"
        )
        doc = json.loads(request.read_text(encoding="utf-8"))
        for side in ("gold", "gate"):
            doc[side]["blackbox_verilog"] = ["bb.v"]
        request.write_text(json.dumps(doc), encoding="utf-8")
        report = run_equiv(str(request))
    assert report["status"] == "equivalent"
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps({**report, **changes}), encoding="utf-8")
    return str(committed), str(request)


def _assert_unverifiable(committed: str, request: str, reason: str, capsys) -> None:
    result = check_equiv_report(committed, request)

    assert result["status"] == "unverifiable"
    [failed] = [entry for entry in result["checks"] if not entry["match"]]
    assert failed["field"] == _PIN
    assert failed["status"] == "unverifiable"
    assert failed["actual"] is None
    assert reason in failed["reason"]
    assert "klt-equiv-check-" not in failed["reason"]
    argv = ["equiv", request, "--check", committed, "--format"]
    assert main([*argv, "json"]) == 4
    assert json.loads(capsys.readouterr().out)["status"] == "unverifiable"
    assert main([*argv, "text"]) == 4
    text = capsys.readouterr().out
    assert f"[UNVERIFIABLE] {_PIN}" in text
    assert "reason:" in text


@pytest.mark.parametrize("error", ["EquivError", "OSError"])
def test_a_reelaboration_that_raises_is_unverifiable(
    tmp_path, monkeypatch, capsys, error
):
    committed, request = _mapped_report(tmp_path)

    def fail(*args, **kwargs):
        if error == "OSError":
            raise OSError("no space left for the elaboration")
        raise equiv_elaboration.EquivError("no space left for the elaboration")

    monkeypatch.setattr(equiv_elaboration, "TemporaryDirectory", fail)

    _assert_unverifiable(committed, request, "no space left", capsys)


def test_a_yosys_error_during_reelaboration_is_unverifiable(tmp_path, capsys):
    committed, request = _mapped_report(tmp_path)
    _replace_file(tmp_path / "impl.vh", "module top(; endmodule\n")

    _assert_unverifiable(committed, request, "ERROR:", capsys)


@pytest.mark.parametrize(
    "declaring,script,stage",
    [
        (False, "equiv_seq_elaborate.ys", "yosys (elaboration)"),
        (True, "equiv_seq_opaque.ys", "yosys (opaque-instance check)"),
    ],
    ids=["elaboration", "opaque-check"],
)
def test_a_reelaboration_that_times_out_is_unverifiable(
    tmp_path, monkeypatch, capsys, declaring, script, stage
):
    committed, request = _mapped_report(tmp_path, declaring=declaring)
    launched = []

    def time_out(cmd, **kwargs):
        launched.append(Path(cmd[2]).name)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    # A real budget, however small, can be beaten by a fast enough Yosys.
    monkeypatch.setattr(equiv_yosys, "run_in_group", time_out)

    _assert_unverifiable(committed, request, f"{stage} did not complete", capsys)
    assert launched == [script] * 3


def test_an_input_edited_during_reelaboration_is_unverifiable(
    tmp_path, monkeypatch, capsys
):
    committed, request = _mapped_report(tmp_path)
    launch = equiv_elaboration._run_yosys_subprocess
    gate = Path(request).parent / "gate.v"

    def edit_then_run(*args, **kwargs):
        gate.write_text('`include "impl.vh"\n\n', encoding="utf-8")
        result = launch(*args, **kwargs)
        gate.write_text('`include "impl.vh"\n', encoding="utf-8")
        return result

    monkeypatch.setattr(equiv_elaboration, "_run_yosys_subprocess", edit_then_run)

    _assert_unverifiable(committed, request, "gate.v' changed during", capsys)


def test_a_report_without_a_timeout_is_unverifiable(tmp_path, capsys):
    committed, request = _mapped_report(tmp_path, timeout_s=None)

    _assert_unverifiable(committed, request, "no positive timeout_s", capsys)


def test_a_completed_reelaboration_with_another_digest_is_drifted(tmp_path, capsys):
    committed, request = _mapped_report(tmp_path)
    _replace_file(tmp_path / "impl.vh", _COUNTER_RTL)

    result = check_equiv_report(committed, request)

    assert result["status"] == "drifted"
    [failed] = [entry for entry in result["checks"] if not entry["match"]]
    assert failed["field"] == _PIN
    assert "status" not in failed and "reason" not in failed
    assert main(["equiv", request, "--check", committed, "--format", "json"]) == 3


def test_an_unread_file_stays_drifted(tmp_path, monkeypatch):
    """Only the elaboration that could not run is ``unverifiable``: any other
    check with ``actual: null`` is still drift."""
    committed, request = _mapped_report(tmp_path)
    monkeypatch.setattr(equiv_report, "_equiv_input_hash", lambda gold, gate: None)

    result = check_equiv_report(committed, request)

    assert result["status"] == "drifted"
    [failed] = [entry for entry in result["checks"] if not entry["match"]]
    assert failed["field"] == "provenance.input.content_hash"
    assert failed["actual"] is None
    assert _PIN not in [entry["field"] for entry in result["checks"]]


def test_an_instance_found_by_reelaboration_that_cannot_be_checked_is_unverifiable(
    tmp_path, monkeypatch, capsys
):
    """The guard aborts an undeclared request's elaboration (#10911); the reason
    is then the follow-up check's, not the guard's Yosys error (#12009)."""
    project = tmp_path / "run dir"  # A quoted directory elaborates first.
    project.mkdir()
    rtl = (
        "(* blackbox *) module mac(input a); endmodule\n"
        "module t(input clk, input d, output reg q);\n"
        "  mac u_m(.a(d));\n"
        "  always @(posedge clk) q <= d;\n"
        "endmodule\n"
    )
    for name in ("gold.v", "gate.v"):
        (project / name).write_text(rtl, encoding="utf-8")
    request = project / "request.json"
    doc = {side: {"sources": [f"{side}.v"], "top": "t"} for side in ("gold", "gate")}
    request.write_text(
        json.dumps({**doc, "engine": "yosys-sequential"}), encoding="utf-8"
    )
    report = run_equiv(str(request))
    assert report["status"] == "inconclusive"
    assert report["provenance"]["input"]["elaboration_hash"]
    committed = project / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")
    launch = equiv_elaboration._run_yosys_subprocess

    def time_out_the_check(script, timeout_s, *args, **kwargs):
        if Path(script).name == "equiv_seq_opaque.ys":
            timeout_s = 0.001
        return launch(script, timeout_s, *args, **kwargs)

    monkeypatch.setattr(equiv_elaboration, "_run_yosys_subprocess", time_out_the_check)

    _assert_unverifiable(
        str(committed),
        str(request),
        "yosys (opaque-instance check) did not complete",
        capsys,
    )

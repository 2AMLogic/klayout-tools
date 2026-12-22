"""Issue #8280: the SDF annotation pipeline is an acyclic leaf.

``functional_verification_sdf_units`` used to reach back into
``functional_verification`` at the bottom of its file for
``_sdf_dropped_report``. The pipeline leaf now owns that helper, so the
back-import is gone -- and because a module-scope cycle still passes every
behavioural test (it only bites on import order) and the static group-edge
lint permits it inside a group, the acyclicity is pinned here in fresh
interpreters, in the manner of ``test_import_isolation.py``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_sdf_pipeline as pipeline
from klayout_tools import functional_verification_sdf_units as sdf_units
from klayout_tools import functional_verification_verilog_top as fvt
from klayout_tools.functional_verification import FunctionalVerificationError

_PROBE_TIMEOUT_S = 120

_PROBE = """
import sys
module, target = sys.argv[1], sys.argv[2]
__import__(module)
print("LOADED" if target in sys.modules else "ABSENT")
"""

_TIMINGCHECK_LINE = "SDF WARNING: route.sdf:7: TIMINGCHECK not supported.\n"
_ACTIONABLE_ERROR_LINE = (
    "SDF ERROR: route.sdf:2976: Unable to match ModPath D -> Q in gcd._647_\n"
)


def test_sdf_units_imports_without_loading_the_orchestrator() -> None:
    """The retired cycle: importing the units module must not drag the
    orchestrator in through a bottom-of-file ``_fv`` back-import."""
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            _PROBE,
            "klayout_tools.functional_verification_sdf_units",
            "klayout_tools.functional_verification",
        ],
        capture_output=True,
        text=True,
        timeout=_PROBE_TIMEOUT_S,
    )
    assert proc.returncode == 0, proc.stderr[-400:]
    assert proc.stdout.strip() == "ABSENT"


def test_sdf_units_source_has_no_orchestrator_import() -> None:
    """The runtime probe above passes for as long as import order happens
    to be kind; the source itself must not name the orchestrator at all."""
    source = Path(sdf_units.__file__).read_text(encoding="utf-8")
    assert "functional_verification as _fv" not in source
    assert "_fv." not in source


def test_functional_verification_re_exports_the_pipeline_names() -> None:
    """Tests and the Verilog-bench module reached these as ``fv.<name>``;
    the split must keep every one reachable under the same path."""
    assert fv.SDF_BENIGN_DIAGNOSTIC_REASONS is pipeline.SDF_BENIGN_DIAGNOSTIC_REASONS
    assert fv._sdf_dropped_report is pipeline._sdf_dropped_report
    assert fv._sdf_annotate_scope is pipeline._sdf_annotate_scope
    assert fv._sdf_extend_sources is pipeline._sdf_extend_sources
    assert fv.prepare_sdf_annotation is pipeline.prepare_sdf_annotation
    assert fv.verify_sdf_diagnostics is pipeline.verify_sdf_diagnostics
    assert sdf_units._sdf_dropped_report is pipeline._sdf_dropped_report


def test_verilog_top_gate_is_a_thin_delegation(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_verilog_top_sdf_gate`` keeps its signature for direct callers and
    hands everything to the one shared gate."""
    calls: list[tuple[object, ...]] = []

    def fake_verify(*args: object) -> dict[str, int]:
        calls.append(args)
        return {"iopath_cond_expression": 1}

    monkeypatch.setattr(fvt, "verify_sdf_diagnostics", fake_verify)
    sdf = {"file": "route.sdf", "corner": "typ", "entries": "all"}
    counts = {"iopath_cond_expression": 1}
    arcs = {"iopath_cond_expression": [{"celltype": "cellx", "from": "CLK", "to": "Q"}]}

    merged = fvt._verilog_top_sdf_gate(sdf, "icarus", "b.log", "t.log", counts, arcs)

    assert merged == {"iopath_cond_expression": 1}
    assert calls == [(sdf, "icarus", "b.log", ["t.log"], counts, arcs)]


def test_verify_sdf_diagnostics_counts_benign_drops_once_per_build(
    tmp_path: Path,
) -> None:
    """Each seed annotates the same build, so a benign diagnostic in every
    seed's log is counted once, while an actionable one in any seed refuses."""
    build_log = tmp_path / "build_icarus.log"
    build_log.write_text("", encoding="utf-8")
    seeds = []
    for index in range(3):
        log = tmp_path / f"test_icarus_init_seed{index}.log"
        log.write_text(_TIMINGCHECK_LINE, encoding="utf-8")
        seeds.append(str(log))

    merged = pipeline.verify_sdf_diagnostics(
        {"file": "route.sdf", "corner": "typ", "entries": "all"},
        "icarus",
        str(build_log),
        seeds,
        {"iopath_cond_expression": 1},
        {},
    )

    assert merged == {"iopath_cond_expression": 1, "timingcheck": 1}


def test_verify_sdf_diagnostics_refuses_on_an_actionable_line_in_any_seed(
    tmp_path: Path,
) -> None:
    build_log = tmp_path / "build_icarus.log"
    build_log.write_text("", encoding="utf-8")
    clean = tmp_path / "test_icarus_init_seed0.log"
    clean.write_text(_TIMINGCHECK_LINE, encoding="utf-8")
    failing = tmp_path / "test_icarus_init_seed1.log"
    failing.write_text(_TIMINGCHECK_LINE + _ACTIONABLE_ERROR_LINE, encoding="utf-8")
    sdf = {"file": "route.sdf", "corner": "typ", "entries": "all"}

    with pytest.raises(FunctionalVerificationError, match="did not fully apply") as exc:
        pipeline.verify_sdf_diagnostics(
            sdf, "icarus", str(build_log), [str(clean), str(failing)], {}, {}
        )

    assert "Unable to match ModPath" in str(exc.value)
    assert exc.value.details == {
        "sdf": {
            "dropped": {
                "timingcheck": {
                    "count": 1,
                    "reason": pipeline.SDF_BENIGN_DIAGNOSTIC_REASONS["timingcheck"],
                }
            }
        }
    }


def test_verify_sdf_diagnostics_is_a_no_op_without_sdf(tmp_path: Path) -> None:
    build_log = tmp_path / "build_icarus.log"
    build_log.write_text(_ACTIONABLE_ERROR_LINE, encoding="utf-8")

    result = pipeline.verify_sdf_diagnostics(None, "icarus", str(build_log), [], {}, {})
    assert result == {}

"""The ``klt lvs`` report's ``timing`` object (issue #11432).

``klt extract`` reports where a run's wall seconds went (``timing.stages``);
``klt lvs`` only narrated them to stderr under ``--progress``, so a slow
``extract_layout``, ``reference_preparation``, ``netlist_preparation`` or
``compare`` was attributable from the heartbeat alone. The report now carries
the run-level timer's ``timing`` in ``klt extract``'s shape. The inline
extraction keeps its own timer; its seconds are credited as ``extract_layout``
and its own ``timing`` -- the extraction's sub-stages -- is published under
that name. ``--check`` never reads it and ``--check --rerun`` excludes it, so
two runs of one request whose timings differ never read as drift.

The timer primitive behind the credit is covered in
``test_extract_progress_cursor.py``. The fixture is the gate-level one of
``tests/lvs_batch_support.py``: three abstracted pads extracted inline.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from klayout_tools import evidence_canonicalize as ec
from klayout_tools.cli import main
from klayout_tools.lvs import check_lvs_report, rerun_lvs_report, run_lvs
from lvs_batch_support import build_repo

_RUN_STAGES = ("reference_preparation", "netlist_preparation", "compare")
_EXTRACTION_STAGES = ("abstract_cell_wiring", "abstract_cell_tied_pin_check")


@pytest.fixture
def pads(tmp_path, monkeypatch):
    """The committed three-pad checkout, as the working directory."""
    repo = build_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    return repo


#: Every stage is rounded to a millisecond, so a sum over the extraction's
#: fifteen of them sits within that rounding of the total: the rule is
#: approximate, as `klt extract` documents it.
_ROUNDING_S = 0.01


def _reconciles(timing: dict) -> bool:
    return sum(timing["stages"].values()) + timing["unattributed_seconds"] == (
        pytest.approx(timing["total_seconds"], abs=_ROUNDING_S)
    )


def test_inline_report_times_each_stage_and_the_extraction(pads, capfd):
    code = main(["lvs", "lvs-pads.json", "--progress", "--format", "json"])
    narrated = capfd.readouterr()
    quiet_code = main(["lvs", "lvs-pads.json", "--no-progress", "--format", "json"])
    quiet = capfd.readouterr()

    assert (code, quiet_code) == (0, 0)
    assert quiet.err == ""
    report, quiet_report = json.loads(narrated.out), json.loads(quiet.out)
    for timing in (report["timing"], quiet_report["timing"]):
        assert {"extract_layout", "reference_conversion", *_RUN_STAGES} <= set(
            timing["stages"]
        )
        assert _reconciles(timing)
        # The extraction's own timer: its sub-stages on its own clock, which
        # starts when the extraction does.
        extraction = timing["extract_layout"]
        assert set(extraction) == {"stages", "total_seconds", "unattributed_seconds"}
        assert set(_EXTRACTION_STAGES) <= set(extraction["stages"])
        assert _reconciles(extraction)
        assert extraction["total_seconds"] == timing["stages"]["extract_layout"]
    # Timings are a measurement of each run; the verdict is not.
    assert report["status"] == quiet_report["status"] == "match"
    assert report["net_correspondence"] == quiet_report["net_correspondence"]
    # The narrated line and the credited seconds agree, and the run-level
    # timer writes no line of its own for the credited stage.
    finished = [
        line
        for line in narrated.err.splitlines()
        if line.startswith("klt extract: extract_layout finished in ")
    ]
    assert len(finished) == 1
    seconds = float(finished[0].split("finished in ")[1].split("s ")[0])
    assert seconds == pytest.approx(
        report["timing"]["extract_layout"]["total_seconds"], abs=0.06
    )
    assert not any(
        "klt lvs: extract_layout" in line for line in narrated.err.splitlines()
    )


def test_credited_extraction_excludes_timer_startup_and_teardown(monkeypatch, capsys):
    from klayout_tools import extract_progress, lvs_progress

    now = 0.0
    monkeypatch.setattr(
        extract_progress, "time", SimpleNamespace(monotonic=lambda: now)
    )

    class SlowTimer(extract_progress.StageTimer):
        def start(self):
            nonlocal now
            now += 2.0
            super().start()

        def close(self):
            nonlocal now
            super().close()
            now += 3.0

    monkeypatch.setattr(lvs_progress, "StageTimer", SlowTimer)
    outer = extract_progress.StageTimer()
    with (
        extract_progress.active_timer(outer),
        lvs_progress.extract_layout_progress(True),
    ):
        now += 1.0
        with extract_progress.stage("devices"):
            now += 4.0

    assert "extract_layout finished in 5.0s" in capsys.readouterr().err
    assert outer.credited["extract_layout"] == {
        "total_seconds": 5.0,
        "unattributed_seconds": 0.0,
        "stages": {"extract_layout": 1.0, "devices": 4.0},
    }
    assert outer.report()["total_seconds"] == 10.0


def test_a_pre_extracted_layout_reports_no_extraction_stage(tmp_path):
    for name in ("layout.spice", "reference.spice"):
        (tmp_path / name).write_text(".subckt top a b\nR1 a b 1k\n.ends\n")
    request = {
        "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "top"},
        "reference": {"netlist": str(tmp_path / "reference.spice"), "top": "top"},
    }
    timing = run_lvs(json.dumps(request))["timing"]

    assert set(_RUN_STAGES) <= set(timing["stages"])
    assert "extract_layout" not in timing["stages"]
    assert "extract_layout" not in timing
    assert _reconciles(timing)


def _committed(pads: Path, report: dict) -> Path:
    """The report saved inside the checkout its paths are relative to."""
    path = pads / "lvs.report.json"
    path.write_text(json.dumps(report))
    return path


def _other_timings(report: dict) -> dict:
    """The same report with the timings a different run would have carried."""
    stale = copy.deepcopy(report)
    stale["timing"]["stages"]["compare"] = 99999.0
    stale["timing"]["extract_layout"]["stages"]["abstract_cell_wiring"] = 1.5
    return stale


def test_check_and_rerun_ignore_timings(pads, capfd):
    """Wall seconds differ between every two runs; verdicts, digests and the
    net correspondence do not, and only the latter are evidence."""
    code = main(["lvs", "lvs-pads.json", "--format", "json"])
    assert code == 0
    report = json.loads(capfd.readouterr().out)
    path = _committed(pads, _other_timings(report))

    assert check_lvs_report(str(path))["status"] == "match"
    rerun = rerun_lvs_report(str(path))
    assert rerun["status"] == "match"
    assert rerun["drift"] == []
    fresh = rerun["fresh"]
    assert fresh["status"] == report["status"] == "match"
    assert (
        fresh["environment"]["layout_sha256"] == report["environment"]["layout_sha256"]
    )
    assert (
        fresh["environment"]["reference_sha256"]
        == report["environment"]["reference_sha256"]
    )
    assert fresh["net_correspondence"] == report["net_correspondence"]
    assert fresh["timing"]["stages"]["compare"] < 99999.0
    code = main(["lvs", "--check", str(path), "--rerun", "--format", "json"])
    payload = json.loads(capfd.readouterr().out)
    assert (code, payload["status"], payload["drift"]) == (0, "match", [])


def test_a_report_committed_before_the_field_verifies_the_same(pads, capfd):
    code = main(["lvs", "lvs-pads.json", "--format", "json"])
    report = json.loads(capfd.readouterr().out)
    assert code == 0
    before = copy.deepcopy(report)
    del before["timing"]
    path = _committed(pads, before)

    assert check_lvs_report(str(path))["status"] == "match"
    assert rerun_lvs_report(str(path))["status"] == "match"
    # The canonical view a consumer commits and diffs drops the measurement.
    assert ec.canonicalize(report, "lvs") == ec.canonicalize(before, "lvs")
    assert "timing" not in ec.canonicalize(_other_timings(report), "lvs")

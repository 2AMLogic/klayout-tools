"""Exclusive stage timing and the parasitics stages of `klt extract` (issue #5716).

A `--parasitics` run used to leave its injection phase in no stage at all
(62% of one measured run was `unattributed_seconds`, with the `--progress`
heartbeat silent throughout) and folded the parasitics compute into
`device_extraction`. `StageTimer.stage` now credits a nested stage's seconds to
the nested stage alone, and the two phases carry their own stage.

Also covers the `l2n_extract_netlist` stage (issue #8469): KLayout's C++
`LayoutToNetlist.extract_netlist()` holds the GIL for minutes on a full die, so
the heartbeat cannot print during it; its entry is narrated with a `note`
instead, so the silence is distinguishable from a hang.

The `advance`/`stage_count` timer primitives (issue #10075) are covered in
`test_extract_progress_cursor.py`, and the abstract-cell sub-stages they
report in `test_extract_abstract_progress.py` -- sibling files for the same
reason as this one's split.

Split out of `test_extract.py` (the per-file size ratchet forbids growing it).
"""

from __future__ import annotations

import io
import time

import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_progress import StageTimer, active_timer, stage
from test_extract import _make_inverter_layout, _write_gds

_NOTE = "no further output until it returns"


def test_nested_stage_time_is_exclusive_and_reconciles():
    timer = StageTimer()
    with active_timer(timer):
        with stage("outer"):
            time.sleep(0.05)
            with stage("inner"):
                time.sleep(0.10)
            time.sleep(0.05)
        time.sleep(0.02)
    timing = timer.report()
    stages = timing["stages"]
    assert stages["inner"] == pytest.approx(0.10, abs=0.04)
    # The parent excludes the child: ~0.10s of its own, not ~0.20s.
    assert stages["outer"] == pytest.approx(0.10, abs=0.04)
    assert sum(stages.values()) + timing["unattributed_seconds"] == pytest.approx(
        timing["total_seconds"], abs=0.01
    )
    assert timing["unattributed_seconds"] > 0


def test_flat_stages_are_unchanged_by_exclusive_accounting():
    timer = StageTimer()
    with active_timer(timer):
        for name in ("a", "b"):
            with stage(name):
                time.sleep(0.03)
    stages = timer.report()["stages"]
    assert set(stages) == {"a", "b"}
    assert all(seconds == pytest.approx(0.03, abs=0.02) for seconds in stages.values())


def test_nested_timer_restores_outer_timer_after_extraction_error():
    outer = StageTimer()
    inner = StageTimer()
    with active_timer(outer):
        with pytest.raises(RuntimeError, match="read failed"):
            with active_timer(inner), stage("read_layout"):
                raise RuntimeError("read failed")
        with stage("after_extract"):
            pass

    assert set(inner.report()["stages"]) == {"read_layout"}
    assert set(outer.report()["stages"]) == {"after_extract"}


def test_repeated_nested_stage_accumulates_and_parent_stays_exclusive():
    timer = StageTimer()
    with active_timer(timer):
        with stage("outer"):
            for _ in range(2):
                with stage("inner"):
                    time.sleep(0.04)
    timing = timer.report()
    assert timing["stages"]["inner"] == pytest.approx(0.08, abs=0.04)
    assert timing["stages"]["outer"] < 0.03
    assert sum(timing["stages"].values()) <= timing["total_seconds"] + 0.01


def test_heartbeat_names_the_open_nested_stage_not_the_parent():
    stream = io.StringIO()
    timer = StageTimer(progress="heartbeat", stream=stream, heartbeat_s=0.02)
    with active_timer(timer):
        with stage("device_extraction"):
            with stage("parasitics_compute"):
                time.sleep(0.2)
    lines = stream.getvalue().splitlines()
    assert any("parasitics_compute still running" in line for line in lines)
    assert not any("device_extraction still running" in line for line in lines)


def test_parasitics_stages_present_only_with_parasitics(tmp_path):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    plain = run_extract(path, "sky130")["timing"]
    assert "parasitics_compute" not in plain["stages"]
    assert "parasitics_inject" not in plain["stages"]

    with_parasitics = run_extract(path, "sky130", parasitics=True)["timing"]
    stages = with_parasitics["stages"]
    assert {"parasitics_compute", "parasitics_inject", "device_extraction"} <= set(
        stages
    )
    assert sum(stages.values()) + with_parasitics[
        "unattributed_seconds"
    ] == pytest.approx(with_parasitics["total_seconds"], abs=0.01)


def test_parasitics_stages_survive_no_netlist(tmp_path):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    timing = run_extract(path, "sky130", parasitics=True, no_netlist=True)["timing"]
    assert "parasitics_compute" in timing["stages"]
    assert "parasitics_inject" in timing["stages"]


def test_parasitics_stages_recorded_when_no_geometry_is_ground_eligible(tmp_path):
    # `build_parasitics_report`'s empty-report branch must still be a stage.
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.create_cell("TOP")
    path = _write_gds(layout, tmp_path / "empty.gds")
    timing = run_extract(path, "sky130", parasitics=True)["timing"]
    assert "parasitics_inject" in timing["stages"]


def test_unsupported_and_unmodeled_diagnostics_have_their_own_stages(tmp_path):
    # Issue #5893: both diagnostics re-read whole-chip marker layers and
    # (for the unsupported-device one) re-run MOS-capacitor recognition, so
    # an unstaged run attributed them to `unattributed_seconds` -- ~70% of
    # wall time on a routed gf180mcu block. They must be attributed, the
    # same contract #3408 set for the normalized hash.
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    result = run_extract(path, "sky130")
    assert {
        "unsupported_devices",
        "unmodeled_marker_diagnostic",
    } <= set(result["timing"]["stages"])
    assert result["timing"]["stages"]["unsupported_devices"] >= 0
    assert result["timing"]["stages"]["unmodeled_marker_diagnostic"] >= 0


def test_stage_note_is_appended_to_the_started_line_only():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer):
        with stage("l2n_extract_netlist", note=_NOTE):
            time.sleep(0.02)
    lines = stream.getvalue().splitlines()
    assert lines[0].endswith(f"l2n_extract_netlist started (0s total) -- {_NOTE}")
    assert lines[1].startswith("klt extract: l2n_extract_netlist finished in")
    assert _NOTE not in lines[1]
    assert set(timer.report()["stages"]) == {"l2n_extract_netlist"}


def test_stage_without_note_keeps_its_started_line_unchanged():
    stream = io.StringIO()
    with active_timer(StageTimer(progress=True, stream=stream)):
        with stage("device_extraction"):
            pass
    assert stream.getvalue().splitlines() == [
        "klt extract: device_extraction started (0s total)",
        "klt extract: device_extraction finished in 0.0s (0s total)",
    ]


def test_stage_note_is_silent_in_heartbeat_mode():
    stream = io.StringIO()
    timer = StageTimer(progress="heartbeat", stream=stream, heartbeat_s=0.02)
    with active_timer(timer):
        with stage("l2n_extract_netlist", note=_NOTE):
            time.sleep(0.1)
    assert "started" not in stream.getvalue()
    assert _NOTE not in stream.getvalue()
    assert "l2n_extract_netlist" in timer.report()["stages"]


def test_stage_note_is_silent_without_progress():
    stream = io.StringIO()
    timer = StageTimer(stream=stream)
    with active_timer(timer):
        with stage("l2n_extract_netlist", note=_NOTE):
            pass
    assert stream.getvalue() == ""
    assert "l2n_extract_netlist" in timer.report()["stages"]


def test_stage_note_is_a_noop_without_an_active_timer():
    with stage("l2n_extract_netlist", note=_NOTE):
        pass


def test_l2n_extract_netlist_stage_closes_cleanly_on_runtime_error():
    from klayout_tools.extract import _extract_connected_netlist

    class _RaisingL2N:
        def extract_netlist(self) -> None:
            raise RuntimeError("unconnected terminal")

    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer), pytest.raises(RuntimeError, match="unconnected terminal"):
        _extract_connected_netlist(_RaisingL2N(), False)  # type: ignore[arg-type]
    lines = stream.getvalue().splitlines()
    assert lines[0].endswith(f"l2n_extract_netlist started (0s total) -- {_NOTE}")
    assert lines[1].startswith("klt extract: l2n_extract_netlist finished in")
    assert "l2n_extract_netlist" in timer.report()["stages"]


def _only(lines: list[str], fragment: str) -> tuple[int, str]:
    hits = [(i, line) for i, line in enumerate(lines) if fragment in line]
    assert len(hits) == 1, (fragment, lines)
    return hits[0]


def test_l2n_extract_netlist_is_narrated_nested_inside_device_extraction(
    tmp_path, capsys
):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    result = run_extract(path, "sky130", progress=True)
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    device_start, _ = _only(lines, "device_extraction started")
    start, started = _only(lines, "l2n_extract_netlist started")
    finish, finished = _only(lines, "l2n_extract_netlist finished in")
    device_finish, _ = _only(lines, "device_extraction finished in")
    assert started.endswith(f" -- {_NOTE}")
    assert _NOTE not in finished
    assert device_start < start < finish < device_finish
    timing = result["timing"]
    assert timing["stages"]["l2n_extract_netlist"] >= 0
    assert sum(timing["stages"].values()) + timing["unattributed_seconds"] == (
        pytest.approx(timing["total_seconds"], abs=0.01)
    )


def test_l2n_extract_netlist_adds_no_stderr_line_in_heartbeat_mode(tmp_path, capsys):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    timing = run_extract(path, "sky130", progress="heartbeat")["timing"]
    assert capsys.readouterr().err == ""
    assert "l2n_extract_netlist" in timing["stages"]


def test_finfet_path_narrates_l2n_extract_netlist(tmp_path, capsys):
    from test_asap7_finfet import _draw_device, _write

    path = _write(_draw_device(), tmp_path)
    result = run_extract(
        path, "asap7", output=str(tmp_path / "dev.spice"), progress=True
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    _, started = _only(captured.err.splitlines(), "l2n_extract_netlist started")
    assert started.endswith(f" -- {_NOTE}")
    assert "l2n_extract_netlist finished in" in captured.err
    assert "l2n_extract_netlist" in result["timing"]["stages"]


def test_lvs_inline_extraction_narrates_l2n_extract_netlist_on_stderr_only(
    tmp_path, capsys
):
    import json

    from klayout_tools.lvs import run_lvs
    from test_lvs import _def_request

    request = _def_request(tmp_path)
    run_extract(
        request["layout"]["file"], "sky130", output=request["reference"]["netlist"]
    )
    capsys.readouterr()
    run_lvs(json.dumps(request), progress=True)
    captured = capsys.readouterr()
    _, started = _only(captured.err.splitlines(), "l2n_extract_netlist started")
    assert started.endswith(f" -- {_NOTE}")
    assert "l2n_extract_netlist finished in" in captured.err
    assert "extract_layout started" in captured.err
    assert "l2n_extract_netlist" not in captured.out
    assert _NOTE not in captured.out

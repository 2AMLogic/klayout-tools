"""Abstract-cell extraction sub-stages and the wiring count (issue #10075).

A 91-minute `--abstract-cells` run on a 470k-instance flat block showed only a
generic `device_extraction still running` heartbeat: the wiring loop probes
and binds each instance's pins one at a time, and nothing said so. The planar
extractor now reports `region_preparation`, the native `l2n_extract_netlist`,
`netlist_postprocess` and -- inside it -- `abstract_cell_wiring`, whose
heartbeat and narrated `finished` line carry `done/total instances` across
every matched cell type. Both CLI entry points are exercised on a fixture with
two matched cell types and repeated placements.

The work after the last instance -- the pin-pad joins and the tied-pin
check -- runs under its own stages (issue #11432): on a 495k-instance block
the count sat at `N/N` for eleven minutes while the wiring stage kept going.

The timer primitives themselves are covered in `test_extract_progress_cursor.py`.
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract_module
import klayout_tools.extract_abstract as abstract_module
import klayout_tools.extract_preflight as preflight_module
import klayout_tools.extract_progress as progress_module
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.extract_progress import StageTimer
from test_extract import (
    _make_abstract_leaf_cell,
    _make_inverter_layout,
    _wire_abstract_instance_pins,
    _write_gds,
)

_NOTE = "no further output until it returns"
_PATTERNS = ("SC_*",)
# Two matched cell types, each placed more than once: five instances in all,
# so the wiring count has to sum across types rather than name either count.
_PLACEMENTS = (
    ("SC_A", (0, 0)),
    ("SC_A", (5000, 0)),
    ("SC_A", (10000, 0)),
    ("SC_B", (0, 6000)),
    ("SC_B", (5000, 6000)),
)
_NESTED = ("region_preparation", "l2n_extract_netlist", "netlist_postprocess")
# The passes after the last instance is wired (issue #11432), each a stage of
# its own inside the wiring stage: the heartbeat never shows `N/N instances`
# while they run.
_POST_WIRING = ("abstract_cell_pin_joins", "abstract_cell_tied_pin_check")


class _FastHeartbeat(StageTimer):
    """A 10 ms heartbeat, so a slowed fixture crosses it within a test."""

    def __init__(self, **kwargs):
        super().__init__(heartbeat_s=0.01, **kwargs)


def _slow_probe(delay: float, spent: list[float] | None = None):
    """Stand-in for `_probe_abstract_pin_net` that takes ``delay`` per pin.

    With ``spent``, it also appends the wall seconds each call took: their sum
    is a floor for the stage that called it, bar the millisecond
    `StageTimer.report()` may round away.
    """
    real = abstract_module._probe_abstract_pin_net

    def probe(*args, **kwargs):
        started = time.monotonic()
        try:
            time.sleep(delay)
            return real(*args, **kwargs)
        finally:
            if spent is not None:
                spent.append(time.monotonic() - started)

    return probe


def _write_abstract_fixture(tmp_path) -> str:
    layout = kdb.Layout()
    leaves = {name: _make_abstract_leaf_cell(layout, name) for name in ("SC_A", "SC_B")}
    top = layout.create_cell("TOP")
    for index, (name, (x, y)) in enumerate(_PLACEMENTS):
        trans = kdb.Trans(kdb.Vector(x, y))
        top.insert(kdb.CellInstArray(leaves[name].cell_index(), trans))
        _wire_abstract_instance_pins(
            top, layout, trans, f"INST{index}_A", f"INST{index}_Y"
        )
    return _write_gds(layout, tmp_path / "abstract.gds")


def _only(lines: list[str], fragment: str) -> tuple[int, str]:
    hits = [(i, line) for i, line in enumerate(lines) if fragment in line]
    assert len(hits) == 1, (fragment, lines)
    return hits[0]


def _counts(stderr: str) -> list[tuple[int, int]]:
    """``(done, total)`` of every ``abstract_cell_wiring`` heartbeat."""
    counts = []
    for line in stderr.splitlines():
        if "abstract_cell_wiring still running" in line:
            match = re.search(r" -- (\d+)/(\d+) instances$", line)
            assert match is not None, line
            counts.append((int(match[1]), int(match[2])))
    return counts


def _reconciles(timing: dict) -> bool:
    return sum(timing["stages"].values()) + timing["unattributed_seconds"] == (
        pytest.approx(timing["total_seconds"], abs=0.01)
    )


def test_abstract_cell_flow_narrates_its_sub_stages_with_the_final_count(
    tmp_path, capsys
):
    path = _write_abstract_fixture(tmp_path)
    result = run_extract(
        path, "sky130", abstract_cell_patterns=_PATTERNS, progress=True
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    device_start, _ = _only(lines, "device_extraction started")
    prep_start, _ = _only(lines, "region_preparation started")
    native_start, native_started = _only(lines, "l2n_extract_netlist started")
    native_finish, _ = _only(lines, "l2n_extract_netlist finished in")
    prep_finish, _ = _only(lines, "region_preparation finished in")
    post_start, _ = _only(lines, "netlist_postprocess started")
    wiring_start, _ = _only(lines, "abstract_cell_wiring started")
    joins_start, _ = _only(lines, "abstract_cell_pin_joins started")
    joins_finish, _ = _only(lines, "abstract_cell_pin_joins finished in")
    check_start, _ = _only(lines, "abstract_cell_tied_pin_check started")
    check_finish, _ = _only(lines, "abstract_cell_tied_pin_check finished in")
    wiring_finish, wiring_finished = _only(lines, "abstract_cell_wiring finished in")
    post_finish, _ = _only(lines, "netlist_postprocess finished in")
    device_finish, _ = _only(lines, "device_extraction finished in")
    assert (
        device_start
        < prep_start
        < native_start
        < native_finish
        < prep_finish
        < post_start
        < wiring_start
        < joins_start
        < joins_finish
        < check_start
        < check_finish
        < wiring_finish
        < post_finish
        < device_finish
    )
    assert native_started.endswith(f" -- {_NOTE}")
    # Shown although wiring finished before any heartbeat could fire.
    assert wiring_finished.endswith(" -- 5/5 instances")
    assert sum("instances" in line for line in lines) == 1
    stages = result["timing"]["stages"]
    assert {"abstract_cell_wiring", *_POST_WIRING, *_NESTED} <= set(stages)
    assert _reconciles(result["timing"])
    assert [entry["instance_count"] for entry in result["abstracted_cells"]] == [3, 2]


def test_sub_stages_without_abstract_cells_carry_no_wiring_stage(tmp_path):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    stages = run_extract(path, "sky130")["timing"]["stages"]
    assert set(_NESTED) <= set(stages)
    assert not {"abstract_cell_wiring", *_POST_WIRING} & set(stages)


def test_overlapping_extractions_report_their_own_stages(tmp_path, monkeypatch):
    abstract_path = _write_abstract_fixture(tmp_path)
    plain_path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    read_layout = preflight_module.read_layout
    abstract_read = threading.Event()
    plain_read = threading.Event()
    release_plain = threading.Event()

    def overlap_reads(layout, path):
        read_layout(layout, path)
        # Both read_layout stages are open. Let the abstract run finish all
        # its work while the plain run is still inside its read stage.
        if path == abstract_path:
            abstract_read.set()
            assert plain_read.wait(timeout=10)
        else:
            plain_read.set()
            assert release_plain.wait(timeout=10)

    monkeypatch.setattr(preflight_module, "read_layout", overlap_reads)
    with ThreadPoolExecutor(max_workers=2) as pool:
        abstract_run = pool.submit(
            run_extract, abstract_path, "sky130", abstract_cell_patterns=_PATTERNS
        )
        assert abstract_read.wait(timeout=10)
        plain_run = pool.submit(run_extract, plain_path, "sky130")
        try:
            abstract = abstract_run.result(timeout=10)
        finally:
            release_plain.set()
        plain = plain_run.result(timeout=10)

    assert [cell["instance_count"] for cell in abstract["abstracted_cells"]] == [3, 2]
    assert plain["abstracted_cells"] == []
    assert "abstract_cell_wiring" in abstract["timing"]["stages"]
    assert "abstract_cell_wiring" not in plain["timing"]["stages"]
    for report in (abstract, plain):
        assert {"read_layout", "device_extraction", *_NESTED} <= set(
            report["timing"]["stages"]
        )
        assert _reconciles(report["timing"])


def test_wiring_heartbeat_reports_monotonic_counts_across_cell_types(
    tmp_path, monkeypatch, capsys
):
    grouping_started = threading.Event()
    grouping_heartbeat = threading.Event()

    class GroupingHeartbeat(_FastHeartbeat):
        def _emit(self, message):
            super()._emit(message)
            if (
                grouping_started.is_set()
                and "abstract_cell_wiring still running" in message
            ):
                grouping_heartbeat.set()

    class PausedPlacements(list):
        def __iter__(self):
            # The helper's first iteration groups placements by cell type.
            # Hold it there until a heartbeat has actually been printed.
            grouping_started.set()
            assert grouping_heartbeat.wait(timeout=5)
            return super().__iter__()

    real_wire = extract_module._wire_abstract_cells

    def wire(layout, deck, l2n, netlist, top_circuit, instances, *args, **kwargs):
        return real_wire(
            layout,
            deck,
            l2n,
            netlist,
            top_circuit,
            PausedPlacements(instances),
            *args,
            **kwargs,
        )

    monkeypatch.setattr(extract_module, "_wire_abstract_cells", wire)
    monkeypatch.setattr(abstract_module, "_probe_abstract_pin_net", _slow_probe(0.03))
    monkeypatch.setattr(progress_module, "StageTimer", GroupingHeartbeat)
    path = _write_abstract_fixture(tmp_path)
    result = run_extract(
        path, "sky130", abstract_cell_patterns=_PATTERNS, progress="heartbeat"
    )
    captured = capsys.readouterr()
    assert "started" not in captured.err
    assert "finished" not in captured.err
    counts = _counts(captured.err)
    assert len(counts) >= 5
    assert {total for _, total in counts} == {5}
    assert counts == sorted(counts)
    assert counts[0] == (0, 5)
    assert counts[-1][0] >= 2
    assert _reconciles(result["timing"])


def test_nested_sub_stage_times_sum_to_the_device_extraction_wall_time(
    tmp_path, monkeypatch, capsys
):
    probe_seconds: list[float] = []
    monkeypatch.setattr(
        abstract_module,
        "_probe_abstract_pin_net",
        _slow_probe(0.03, probe_seconds),
    )
    path = _write_abstract_fixture(tmp_path)
    result = run_extract(
        path, "sky130", abstract_cell_patterns=_PATTERNS, progress=True
    )
    captured = capsys.readouterr()
    _, device_finished = _only(
        captured.err.splitlines(), "device_extraction finished in"
    )
    wall = float(re.search(r"finished in ([\d.]+)s", device_finished).group(1))
    stages = result["timing"]["stages"]
    assert len(probe_seconds) == 2 * len(_PLACEMENTS)
    assert stages["abstract_cell_wiring"] >= sum(probe_seconds) - 0.001
    # The `finished in` line is wall time inside the stage; under exclusive
    # accounting it is the parent's own seconds plus every nested stage's.
    assert stages["device_extraction"] + sum(
        stages[name] for name in (*_NESTED, "abstract_cell_wiring", *_POST_WIRING)
    ) == pytest.approx(wall, abs=0.15)
    assert _reconciles(result["timing"])


def test_work_after_the_last_instance_is_its_own_stage_not_the_full_count(
    tmp_path, monkeypatch, capsys
):
    """The count reaching `N/N` used to read as finished while the wiring
    stage ran on through the pin-pad joins and the tied-pin check (issue
    #11432). Each is a stage of its own now: while the check runs the
    heartbeat names it and carries no instance count, and its seconds are
    not the wiring stage's."""
    check_named = threading.Event()
    held: list[float] = []

    class HeldCheck(_FastHeartbeat):
        def _emit(self, message):
            super()._emit(message)
            if "abstract_cell_tied_pin_check still running" in message:
                check_named.set()

    real_tied = abstract_module.tied_instances

    def held_check(wired):
        # Stands in for a check that reads every instance of a large block.
        started = time.monotonic()
        assert check_named.wait(timeout=5)
        time.sleep(0.03)
        held.append(time.monotonic() - started)
        return real_tied(wired)

    monkeypatch.setattr(abstract_module, "tied_instances", held_check)
    monkeypatch.setattr(progress_module, "StageTimer", HeldCheck)
    path = _write_abstract_fixture(tmp_path)
    result = run_extract(
        path, "sky130", abstract_cell_patterns=_PATTERNS, progress=True
    )
    lines = capsys.readouterr().err.splitlines()
    started, _ = _only(lines, "abstract_cell_tied_pin_check started")
    finished, _ = _only(lines, "abstract_cell_tied_pin_check finished in")
    assert lines[started + 1 : finished]
    assert all(
        line.startswith("klt extract: abstract_cell_tied_pin_check still running")
        for line in lines[started + 1 : finished]
    )
    assert (
        _only(lines, "abstract_cell_pin_joins finished in")[0]
        < started
        < finished
        < _only(lines, "abstract_cell_wiring finished in")[0]
    )
    stages = result["timing"]["stages"]
    assert set(_POST_WIRING) <= set(stages)
    assert stages["abstract_cell_tied_pin_check"] >= held[0] - 0.001
    assert stages["abstract_cell_wiring"] < held[0]
    assert _reconciles(result["timing"])


def _lvs_request(tmp_path, path: str) -> str:
    reference = tmp_path / "ref.spice"
    run_extract(path, "sky130", output=str(reference), abstract_cell_patterns=_PATTERNS)
    request_path = tmp_path / "lvs.json"
    request_path.write_text(
        json.dumps(
            {
                "layout": {
                    "file": path,
                    "deck": "sky130",
                    "abstract_cells": list(_PATTERNS),
                },
                "reference": {"netlist": str(reference)},
            }
        )
    )
    return str(request_path)


def test_extract_cli_narrates_the_wiring_count_and_keeps_stdout_json(tmp_path, capsys):
    path = _write_abstract_fixture(tmp_path)
    code = main(
        [
            "extract",
            path,
            "--deck",
            "sky130",
            "--abstract-cells",
            "SC_*",
            "--progress",
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    report = json.loads(captured.out)
    assert "klt extract:" not in captured.out
    assert "abstract_cell_wiring" in report["timing"]["stages"]
    assert _reconciles(report["timing"])
    lines = captured.err.splitlines()
    _, wiring_finished = _only(lines, "abstract_cell_wiring finished in")
    assert wiring_finished.endswith(" -- 5/5 instances")
    assert sum("instances" in line for line in lines) == 1


def test_extract_cli_abstract_cells_is_silent_with_progress_disabled(tmp_path, capsys):
    path = _write_abstract_fixture(tmp_path)
    code = main(
        [
            "extract",
            path,
            "--deck",
            "sky130",
            "--abstract-cells",
            "SC_*",
            "--no-progress",
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert "abstract_cell_wiring" in json.loads(captured.out)["timing"]["stages"]


def test_lvs_cli_inline_abstract_cells_narrates_wiring_on_stderr_only(tmp_path, capfd):
    path = _write_abstract_fixture(tmp_path)
    request_path = _lvs_request(tmp_path, path)
    code = main(["lvs", request_path, "--progress", "--format", "json"])
    captured = capfd.readouterr()
    assert code == 0
    report = json.loads(captured.out)
    assert report["status"] == "match", report["mismatches"]
    assert [entry["instance_count"] for entry in report["abstracted_cells"]] == [3, 2]
    assert "klt extract:" not in captured.out
    assert "instances" not in captured.out
    lines = captured.err.splitlines()
    _, wiring_finished = _only(lines, "abstract_cell_wiring finished in")
    assert wiring_finished.endswith(" -- 5/5 instances")
    assert sum("instances" in line for line in lines) == 1
    assert _only(lines, "l2n_extract_netlist started")[1].endswith(f" -- {_NOTE}")
    assert (
        _only(lines, "extract_layout started")[0]
        < _only(lines, "abstract_cell_wiring started")[0]
        < _only(lines, "abstract_cell_tied_pin_check finished in")[0]
        < _only(lines, "extract_layout finished in")[0]
    )


def test_lvs_cli_inline_abstract_cells_is_silent_with_progress_disabled(
    tmp_path, capfd
):
    path = _write_abstract_fixture(tmp_path)
    request_path = _lvs_request(tmp_path, path)
    code = main(["lvs", request_path, "--no-progress", "--format", "json"])
    captured = capfd.readouterr()
    assert code == 0
    assert captured.err == ""
    assert json.loads(captured.out)["status"] == "match"

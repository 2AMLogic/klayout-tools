"""Arithmetic auto trials use their own ABC statistics after a missing stime log."""

import pytest

from klayout_tools import synthesize
from klayout_tools.synthesize_abc_timing import (
    ABC_STATS_DUMP_FILENAME,
    ABC_STIME_CAPTURE_SCRIPT,
)
from klayout_tools.synthesize_arithmetic import _EngineOptions, _measure_candidate
from test_synthesize import _ABC_STIME_LINE
from test_synthesize_abc_capture_cwd import (
    _capture_stub_yosys,
    _mapping_cwd,
    _native_stub_yosys,
    _record_spawns,
)
from test_synthesize_abc_stime_capture import (
    _MULTI_REGION_DUMP,
    _SINGLE_REGION_BANNER,
    _SINGLE_REGION_DUMP,
)


def _measure(tmp_path, monkeypatch, label):
    """An unavailable whole-netlist STA path selects the actual ABC reader."""
    monkeypatch.setattr(synthesize, "_read_sta_timing", lambda *args: (None, "absent"))
    measured = _measure_candidate(
        label=label,
        trial_dir=str(tmp_path / label),
        resolved_sources=["/abs/design.v"],
        hdl_toplevel="gcd",
        engine_options=_EngineOptions(
            liberty_path="/abs/lib.lib",
            cell_library="sky130_fd_sc_hd",
            delay_target_ps=2000,
            dont_use_globs=(),
            tie_cells=None,
            constr_inputs=("driver_cell", 1.0),
        ),
        adder_sources=(),
        adder_techmap_path=None,
    )
    assert measured is not None
    return measured


def _trial(tmp_path, monkeypatch, label, dump, log=_SINGLE_REGION_BANNER):
    _capture_stub_yosys(monkeypatch, abc_log_text=log, stats_dump=dump)
    spawns = _record_spawns(monkeypatch)
    measured = _measure(tmp_path, monkeypatch, label)
    return measured["delay_ns"], spawns


def test_distinct_trials_and_replay_without_a_fresh_dump(tmp_path, monkeypatch):
    assert _trial(tmp_path, monkeypatch, "default", _SINGLE_REGION_DUMP)[0] == 0.771
    alternate = _SINGLE_REGION_DUMP.replace("771", "925")
    assert _trial(tmp_path, monkeypatch, "ripple", alternate)[0] == 0.925
    assert _trial(tmp_path, monkeypatch, "ripple", None)[0] is None
    assert not (tmp_path / "ripple" / ABC_STATS_DUMP_FILENAME).exists()
    assert (
        tmp_path / "default" / ABC_STATS_DUMP_FILENAME
    ).read_text() == _SINGLE_REGION_DUMP


def test_wasi_trial_runs_from_its_own_trial_directory(tmp_path, monkeypatch):
    """With the capture staged, the trial's Yosys runs from the trial
    directory so ABC's dump lands there (issue #7010)."""
    _, spawns = _trial(tmp_path, monkeypatch, "trial", _SINGLE_REGION_DUMP)

    trial_dir = tmp_path / "trial"
    assert _mapping_cwd(spawns, "synth_gcd") == [str(trial_dir)]
    assert (trial_dir / ABC_STATS_DUMP_FILENAME).is_file()
    assert (trial_dir / ABC_STIME_CAPTURE_SCRIPT).is_file()


def test_native_trial_keeps_no_cwd_and_stages_nothing(tmp_path, monkeypatch):
    """Issue #9249: a native engine's trial reads the `stime` line its own
    ABC log carries, so nothing is staged and Yosys spawns with no `cwd`
    override -- the trial script embeds absolute paths only."""
    _native_stub_yosys(monkeypatch)
    spawns = _record_spawns(monkeypatch)

    measured = _measure(tmp_path, monkeypatch, "trial")

    assert measured["delay_ns"] == pytest.approx(2.48593)
    assert _mapping_cwd(spawns, "synth_gcd") == [None]
    trial_dir = tmp_path / "trial"
    assert not (trial_dir / ABC_STATS_DUMP_FILENAME).exists()
    assert not (trial_dir / ABC_STIME_CAPTURE_SCRIPT).exists()


@pytest.mark.parametrize("dump", ["unreadable", _MULTI_REGION_DUMP])
def test_ambiguous_or_malformed_trial_dump_has_no_delay(tmp_path, monkeypatch, dump):
    assert _trial(tmp_path, monkeypatch, "trial", dump)[0] is None


def test_trial_keeps_precise_log_timing(tmp_path, monkeypatch):
    log = _SINGLE_REGION_BANNER + _ABC_STIME_LINE + "\n"
    delay_ns, _ = _trial(tmp_path, monkeypatch, "trial", _SINGLE_REGION_DUMP, log)
    assert delay_ns == pytest.approx(2.48593)

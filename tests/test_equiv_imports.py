"""Import compatibility for the replay and sequential module splits."""

import pytest

from klayout_tools import (
    _paths,
    equiv_errors,
    equiv_replay,
    equiv_report,
    equiv_stage,
    equiv_yosys,
)


def test_replay_imports():
    from klayout_tools.equiv_replay import (
        EquivError,
        resolve_sim_backend,
        resolve_tool_binary,
    )

    assert EquivError is equiv_errors.EquivError
    assert resolve_tool_binary is _paths.resolve_tool_binary
    with pytest.raises(EquivError):
        resolve_sim_backend("unknown", {})


def test_sequential_imports():
    from klayout_tools.equiv_sequential import (
        UNPROVEN_EQUIV_RE,
        _build_report,
        _decode_bin,
        _side_prep_lines,
        diverging_names,
        run_counterexample_confirmation,
    )

    assert diverging_names is equiv_replay.diverging_names
    assert (
        run_counterexample_confirmation is equiv_replay.run_counterexample_confirmation
    )
    assert UNPROVEN_EQUIV_RE is equiv_stage.UNPROVEN_EQUIV_RE
    assert _build_report is equiv_report._build_report
    assert _decode_bin is equiv_yosys._decode_bin
    assert _side_prep_lines is equiv_yosys._side_prep_lines

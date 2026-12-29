"""Issue #11817: a spliced SDF diagnostic is recognised whatever the width of
the log line's simulation time.

cocotb right-aligns ``<sim-time><unit>`` in 11 columns, so from 100000.00 ns
there is no leading space: the time is glued onto whatever Icarus had written
of its own line when the flush cut it. The #2996 splice exemption required
that space, so a benign ``TIMINGCHECK`` warning cut there failed the run.

The splice cases for narrower, space-padded times stay in
``test_functional_verification``, whose fixtures these tests use.
"""

from __future__ import annotations

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner as _FakeRunner
from klayout_tools import functional_verification as fv
from klayout_tools.functional_verification import run_functional_verification
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _sdf_request,
    _stub_runner,
    _write,
)

_HEAD = "SDF WARNING: /abs/path/klt_sdf_safe.sdf:210786: "
_TIMINGCHECK_LINE = _HEAD + "TIMINGCHECK not supported."
_ERROR_LINE = "SDF ERROR: route.sdf:2976: Unable to match ModPath D -> Q in gcd._647_"


def _spliced(cut: str, time: str, orphan: str = "IMINGCHECK not supported.") -> str:
    """``cut`` of a warning, a whole cocotb log line, then the orphaned tail."""
    return (
        f"{_HEAD}{cut}{time}ns INFO     cocotb.klt_sdf_dut_wrapper         "
        f"watching the outputs\n{orphan}\n"
    )


@pytest.mark.parametrize(
    "transcript",
    [
        pytest.param(_spliced("T", "100000.00"), id="fills-the-field"),
        pytest.param(_spliced("T", "1953350.00"), id="overflows-the-field"),
        # The cut message itself may end in a digit or "." (``CO`` + ``ND
        # D==1 ...``), which then runs straight into the time.
        pytest.param(_spliced("COND D==1", "100000.00"), id="after-a-digit"),
        pytest.param(_spliced("not supported.", "100000.00"), id="after-a-dot"),
    ],
)
def test_scan_drops_a_splice_with_no_space_before_the_time(tmp_path, transcript):
    """Counted as neither actionable nor benign."""
    log = _write(tmp_path / "test_icarus.log", transcript)

    assert fv._scan_sdf_diagnostics(log) == ([], {})


def test_scan_keeps_intact_siblings_of_a_full_width_splice(tmp_path):
    log = _write(
        tmp_path / "test_icarus.log",
        f"{_TIMINGCHECK_LINE}\n{_spliced('T', '1953350.00')}{_ERROR_LINE}\n",
    )

    assert fv._scan_sdf_diagnostics(log) == ([_ERROR_LINE], {"timingcheck": 1})


def test_scan_keeps_a_time_like_path_without_a_log_level(tmp_path):
    """A time alone is not a cocotb log header; the level and logger must
    follow it."""
    line = "SDF ERROR: /runs/100000ns/route.sdf:9: Could not find intermodpath!"
    log = _write(tmp_path / "test_icarus.log", line + "\n")

    assert fv._scan_sdf_diagnostics(log) == ([line], {})


def test_stubbed_sdf_tolerates_a_full_width_splice(tmp_path, monkeypatch):
    """End to end: the run the issue saw refused after a passing test."""
    request_path = _sdf_request(tmp_path)
    _stub_runner(
        monkeypatch,
        _FakeRunner(
            _RESULTS_XML_WITH_SKIP,
            extra_test_log=_spliced("T", "1953350.00"),
        ),
    )

    report = run_functional_verification(request_path)

    assert report["status"] == "pass"
    assert report["environment"]["sdf"]["annotated"] is True

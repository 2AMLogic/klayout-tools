"""Real-`ngspice` tests for the precision of step-scoped `.meas` cards (issue
#10191).

The `analysis_steps[]` half of the "Measurement output precision" cases in
`tests/test_sim.py`, in its own file because that module sits at the
repository's per-file size ratchet. The bench, request writer and log-token
helpers are shared with it rather than duplicated; only the runner differs,
because a step sequence is declared as `analysis_steps[]` and the derived
figures are its top-level `measurements[]`.

Inside a step a `.meas` card runs as ngspice's control-scope `meas` command,
which stores its result through C `%e` -- six decimals, seven significant
digits -- whatever `measureprec`, `numdgt` or `NGSPICE_MEAS_PRECISION` say. The
result *line* is still printed at `measureprec` digits, but neither the
reported value nor a `<step>.<name>` reference in a derived `expr` reads that
line. These cases pin that cap on every engine, beside the step-scoped `expr`
that is not capped.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim
from test_sim import (
    _DIVIDER_ANALYTIC,
    _MEAS_PREC_INIT,
    _MEASUREPREC_MIN_MAJOR,
    _mantissa_decimals,
    _ngspice_major,
    _raw_value_token,
    _run_precision_request,
    _write_precision_divider,
    _write_request,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_STEP_AVG_CARD = ".meas tran vavg AVG v(out) FROM=50n TO=100n"
#: C `%e` of 2000.1 / 3000.1, the vector the `meas` command stores.
_STEP_CARD_SEVEN_DIGITS = 0.6666778


def _run_steps_request(
    tmp_path: Path, monkeypatch, *, steps: list[dict], measurements: list[dict]
) -> tuple[dict, str]:
    """Run one `analysis_steps[]` request against real ngspice on the
    precision divider with `measureprec=12`/`numdgt=12` and ambient precision
    configuration neutralised; return `(corner, raw_log_text)`."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("NGSPICE_MEAS_PRECISION", raising=False)
    _write_precision_divider(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "divider.spice",
            "analysis_steps": steps,
            "measurements": measurements,
            "options": {"keep_artifacts": True, "ngspice_init": _MEAS_PREC_INIT},
        },
    )
    report = sim.run_sim(
        str(request), artifacts_dir=str(tmp_path / "art"), backend="local"
    )
    assert report["status"] == "pass"
    (corner,) = report["corners"]
    assert corner["diagnostics"] == []
    return corner, Path(corner["artifacts"]["log"]).read_text()


def _wave_step() -> dict:
    """One transient step with a windowed-average card and a whole-sweep
    `expr` of the same flat quantity."""
    return {
        "name": "wave",
        "analysis": {"kind": "tran", "args": "1n 100n"},
        "measurements": [
            {"name": "vavg", "unit": "V", "spice": _STEP_AVG_CARD},
            {"name": "vmean", "unit": "V", "expr": "mean(v(out))"},
        ],
    }


@_SKIP_NO_NGSPICE
def test_step_card_capped_at_seven_digits_whatever_measureprec(tmp_path, monkeypatch):
    """The issue's reproduction. `measureprec=12` widens the card's result
    line but not the value klt reports or the one a derived `expr` reads:
    both are the seven-digit vector the `meas` command stored, so the report
    stays self-consistent and the derived figure carries the card's rounding.
    The step-scoped `expr` beside it is widened by `numdgt`, and the scalar
    form reports the same card at full `measureprec` digits."""
    corner, log = _run_steps_request(
        tmp_path,
        monkeypatch,
        steps=[_wave_step()],
        measurements=[{"name": "delta", "unit": "V", "expr": "wave.vavg - wave.vmean"}],
    )
    values = {m["name"]: m["value"] for m in corner["measurements"]}
    assert all(m["status"] == "pass" for m in corner["measurements"])
    # The card: the reported value is the stored vector's print, not the line.
    assert values["wave.vavg"] == _STEP_CARD_SEVEN_DIGITS
    assert values["wave.vavg"] == float(_raw_value_token(log, "wave__vavg"))
    if _ngspice_major(tmp_path) >= _MEASUREPREC_MIN_MAJOR:
        line = _raw_value_token(log, "vavg")
        assert _mantissa_decimals(line) >= 12
        assert float(line) == pytest.approx(_DIVIDER_ANALYTIC, abs=1e-10, rel=0)
        assert float(line) != values["wave.vavg"]
        # The same card and init as a scalar analysis reports the line.
        (tmp_path / "scalar").mkdir()
        scalar, scalar_log = _run_precision_request(
            tmp_path / "scalar",
            monkeypatch,
            analysis={"kind": "tran", "args": "1n 100n"},
            measurements=[{"name": "vavg", "unit": "V", "spice": _STEP_AVG_CARD}],
            ngspice_init=_MEAS_PREC_INIT,
        )
        (m,) = scalar["measurements"]
        assert m["value"] == float(_raw_value_token(scalar_log, "vavg"))
        assert m["value"] == pytest.approx(_DIVIDER_ANALYTIC, abs=1e-10, rel=0)
    # The step-scoped `expr`: a `let` vector is the solver's double.
    assert values["wave.vmean"] == pytest.approx(_DIVIDER_ANALYTIC, abs=1e-10, rel=0)
    # A derived `expr` reads the card's stored vector: it agrees with the
    # reported values to the last digit, and so carries the card's rounding
    # where the exact difference is 0.
    assert values["delta"] == pytest.approx(
        values["wave.vavg"] - values["wave.vmean"], abs=1e-13, rel=0
    )
    assert abs(values["delta"]) > 1e-12


@_SKIP_NO_NGSPICE
def test_step_card_reused_name_reports_each_step_at_seven_digits(tmp_path, monkeypatch):
    """Two steps that reuse the local card name `vavg` each report their own
    seven-digit value under `measureprec=12`."""
    lo, hi = _wave_step(), _wave_step()
    lo.update(name="lo", alter={"VIN": 1.0})
    lo["measurements"] = lo["measurements"][:1]
    hi.update(name="hi", alter={"VIN": 3.0})
    hi["measurements"] = hi["measurements"][:1]
    corner, _log = _run_steps_request(
        tmp_path, monkeypatch, steps=[lo, hi], measurements=[]
    )
    values = {m["name"]: m["value"] for m in corner["measurements"]}
    assert sorted(values) == ["hi.vavg", "lo.vavg"]
    assert values["lo.vavg"] == _STEP_CARD_SEVEN_DIGITS
    assert values["hi.vavg"] == float(f"{3 * _DIVIDER_ANALYTIC:e}")

"""`klt synthesize` refusals of unusable clock periods (issues #10249, #10291).

A sibling of `tests/test_synthesize.py`, whose request fixtures it shares.
Every refused case is refused during request validation, so none needs Yosys;
the accepted boundary controls run against the stubbed engine.
"""

from __future__ import annotations

import json
import re

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import _patch_yosys_run
from klayout_tools.cli import main
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from test_synthesize import (
    _GCD_RTL,
    _abs_path,
    _base_request,
    _make_pdk_install,
    _script_abc_line,
    _stub_yosys_success,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_INF = float("inf")

_OUTSIDE_ABC_RANGE = r"outside the ABC delay target range \(1 to 2147483647 ps\)"

_NON_REPRESENTABLE_PERIODS = [
    pytest.param(_INF, "must be a positive number", id="Infinity"),
    pytest.param(-_INF, "must be a positive number", id="-Infinity"),
    pytest.param(float("nan"), "must be a positive number", id="NaN"),
    pytest.param(10**400, "must be a positive number", id="int-past-float-range"),
    pytest.param(
        1e308,
        r"\(1e\+308\) is too large to express in picoseconds",
        id="float-overflows-picoseconds",
    ),
    pytest.param(
        10**308,
        r"\(1\d{308}\) is too large to express in picoseconds",
        id="int-overflows-picoseconds",
    ),
]

_OUT_OF_ABC_RANGE_PERIODS = [
    pytest.param(
        0.0005,
        rf"\(0\.0005\) rounds to 0 ps, {_OUTSIDE_ABC_RANGE}",
        id="rounds-to-zero-ps",
    ),
    pytest.param(
        2147483.648,
        rf"\(2147483\.648\) rounds to 2147483648 ps, {_OUTSIDE_ABC_RANGE}",
        id="one-ps-past-abc-int",
    ),
    pytest.param(
        4294968,
        rf"\(4294968\) rounds to 4294968000 ps, {_OUTSIDE_ABC_RANGE}",
        id="wraps-inside-abc-int",
    ),
    pytest.param(
        1e290,
        rf"\(1e\+290\) rounds to 1\d{{293}} ps, {_OUTSIDE_ABC_RANGE}",
        id="large-finite-past-abc-int",
    ),
]

_REFUSED_PERIODS = _NON_REPRESENTABLE_PERIODS + _OUT_OF_ABC_RANGE_PERIODS

_ACCEPTED_PERIODS = [
    pytest.param(0.001, 1, id="minimum-target"),
    pytest.param(2147483.647, 2147483647, id="maximum-target"),
    pytest.param(2147483.6474, 2147483647, id="rounds-down-to-maximum-target"),
]

_PERIOD_SITES = [
    pytest.param(
        lambda period: {"clock_period_ns": period},
        r"request\.constraints\.clock_period_ns",
        id="clock_period_ns",
    ),
    pytest.param(
        lambda period: {
            "clocks": [
                {"port": "clk_a", "period_ns": 5},
                {"port": "clk_b", "period_ns": period},
            ]
        },
        r"request\.constraints\.clocks\[1\]\.period_ns",
        id="clocks-period-indexed",
    ),
]

_TARGET_SITES = [
    pytest.param(lambda period: {"clock_period_ns": period}, id="clock_period_ns"),
    pytest.param(
        lambda period: {"clocks": [{"port": "clk", "period_ns": period}]},
        id="tightest-clock-period",
    ),
]

_SHADOWED_SITES = [
    pytest.param(
        lambda period: {
            "clocks": [
                {"port": "clk_a", "period_ns": period},
                {"port": "clk_b", "period_ns": 5},
            ]
        },
        r"request\.constraints\.clocks\[0\]\.period_ns",
        id="looser-clock-before-the-tightest",
    ),
    pytest.param(
        lambda period: {
            "clock_period_ns": 10,
            "clocks": [{"port": "clk_b", "period_ns": period}],
        },
        r"request\.constraints\.clocks\[0\]\.period_ns",
        id="beside-explicit-global-period",
    ),
]


def _refused_period_request(tmp_path, monkeypatch, constraints) -> str:
    _isolate_pdk(monkeypatch, tmp_path)
    _write(tmp_path / "gcd.v", _GCD_RTL)
    return _write_request(
        tmp_path / "request.json", _base_request(constraints=constraints)
    )


def _accepted_period_request(tmp_path, monkeypatch, constraints) -> str:
    """A request that reaches the (stubbed) engine: an isolated PDK install
    and a `.git` marker, so the response's `script_path` is repo-relative
    like every `tests/test_synthesize.py` run."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    (tmp_path / ".git").mkdir()
    _write(tmp_path / "gcd.v", _GCD_RTL)
    return _write_request(
        tmp_path / "request.json", _base_request(constraints=constraints)
    )


def _refuse_yosys(monkeypatch) -> None:
    """Fail the test if Yosys is invoked: a refused period must never reach
    an engine (issue #10249)."""

    def refuse_run(cmd, **kwargs):
        pytest.fail(f"Yosys ran before the clock period was refused: {cmd}")

    _patch_yosys_run(monkeypatch, refuse_run)


@pytest.mark.parametrize("build, field", _PERIOD_SITES)
@pytest.mark.parametrize("period, refusal", _REFUSED_PERIODS)
def test_run_synthesize_refuses_unusable_period_before_yosys(
    tmp_path, monkeypatch, period, refusal, build, field
):
    """`NaN`, `Infinity`, `-Infinity`, an integer too large for a float and a
    finite period that overflows the picosecond conversion are each a
    `SynthesizeError` naming the offending field -- with its index for a
    named clock -- raised before Yosys runs (issue #10249); so is a finite
    period whose rounded picosecond target falls outside ABC's integer range
    (issue #10291)."""
    request_path = _refused_period_request(tmp_path, monkeypatch, build(period))
    _refuse_yosys(monkeypatch)

    with pytest.raises(SynthesizeError, match=f"{field} {refusal}"):
        run_synthesize(request_path)


@pytest.mark.parametrize("build, field", _SHADOWED_SITES)
@pytest.mark.parametrize("period, refusal", _OUT_OF_ABC_RANGE_PERIODS)
def test_run_synthesize_names_out_of_range_clock_even_when_not_the_target(
    tmp_path, monkeypatch, period, refusal, build, field
):
    """Every listed clock is checked before the single global target is
    chosen, so an out-of-range `clocks[i].period_ns` is refused by index even
    when a tighter clock -- or an explicit `clock_period_ns` -- would have
    kept it from ever becoming `-D` (issue #10291)."""
    request_path = _refused_period_request(tmp_path, monkeypatch, build(period))
    _refuse_yosys(monkeypatch)

    with pytest.raises(SynthesizeError, match=f"{field} {refusal}"):
        run_synthesize(request_path)


@pytest.mark.parametrize("build", _TARGET_SITES)
@pytest.mark.parametrize("period, expected_ps", _ACCEPTED_PERIODS)
def test_run_synthesize_accepts_boundary_delay_targets(
    tmp_path, monkeypatch, period, expected_ps, build
):
    """A period whose rounded picosecond target is exactly 1 or 2147483647 is
    accepted and handed to ABC unchanged, for the global period and for the
    tightest listed clock alike. The bound is applied *after* rounding, so
    `2147483.6474` ns (2147483647.4 ps) is the maximum target rather than a
    refusal (issue #10291)."""
    request_path = _accepted_period_request(tmp_path, monkeypatch, build(period))
    _stub_yosys_success(monkeypatch)

    report = run_synthesize(request_path)

    assert report["timing"]["delay_target_ps"] == expected_ps
    assert report["clock_targets"]["delay_target_ps"] == expected_ps
    assert (
        f" -D {expected_ps} "
        in _script_abc_line(_abs_path(report["script_path"], tmp_path)) + " "
    )


@pytest.mark.parametrize("build, field", _PERIOD_SITES)
@pytest.mark.parametrize("period, refusal", _REFUSED_PERIODS)
def test_cli_json_reports_unusable_period_in_error_envelope(
    tmp_path, monkeypatch, capsys, period, refusal, build, field
):
    """`klt synthesize --format json` exits 1 and writes the synthesis error
    envelope to stderr for a refused period, never a traceback."""
    request_path = _refused_period_request(tmp_path, monkeypatch, build(period))
    _refuse_yosys(monkeypatch)

    exit_code = main(["synthesize", request_path, "--format", "json"])

    assert exit_code == 1
    err = json.loads(capsys.readouterr().err)
    assert err["schema_version"] == 1
    assert err["error"]["command"] == "synthesize"
    assert re.search(f"{field} {refusal}", err["error"]["message"])

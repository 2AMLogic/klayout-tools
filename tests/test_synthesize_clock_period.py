"""`klt synthesize` refusals of unusable clock periods (issue #10249).

A sibling of `tests/test_synthesize.py`, whose request fixtures it shares.
Every case is refused during request validation, so none needs Yosys.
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
    _base_request,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_INF = float("inf")

_REFUSED_PERIODS = [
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


def _refused_period_request(tmp_path, monkeypatch, constraints) -> str:
    _isolate_pdk(monkeypatch, tmp_path)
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
    named clock -- raised before Yosys runs (issue #10249)."""
    request_path = _refused_period_request(tmp_path, monkeypatch, build(period))
    _refuse_yosys(monkeypatch)

    with pytest.raises(SynthesizeError, match=f"{field} {refusal}"):
        run_synthesize(request_path)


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

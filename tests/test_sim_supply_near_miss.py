"""A `corners.supply_v` key that drops or mistypes its source's type letter
(issue #9463).

The key is the voltage source's *full* element name: a source `Vclkhi` is
keyed `vclkhi`, and a bare `clkhi` addresses nothing -- ngspice-47 only logs
`Error: no such device or model name clkhi` (verified against a real run) and
simulates the nominal value in every corner. With a fully resolved include
closure the key was already refused (#2894); this issue adds the near-miss
hint to that refusal, and a report-level `supply_v_near_miss` warning when the
closure is unresolved and the key therefore cannot be refused.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from test_sim_save_mode import _capture_decks

_CODE = "supply_v_near_miss"
_TRAN = {"kind": "tran", "args": "1n 1u"}
_UNRESOLVED = ".lib /nonexistent/pdk.lib tt\nVclkhi clk 0 dc 1\nR1 clk 0 1k\n"
_RESOLVED = "Vclkhi clk 0 dc 1\nR1 clk 0 1k\n"

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


def _validate(tmp_path, body, key, name="root.sp"):
    (tmp_path / name).write_text(body)
    points = [sim.CornerPoint(None, {key: 1.0}, 27)]
    return sim._validate_supply_override_targets(str(tmp_path / name), points)


def _request(tmp_path, body, key):
    (tmp_path / "body.spice").write_text(body)
    request = {
        "netlist": "body.spice",
        "analysis": _TRAN,
        "corners": {"supply_v": {key: [1.0]}},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def _report_warnings(report):
    return [d for d in report.get("diagnostics", []) if d["code"] == _CODE]


# --------------------------------------------------------------------------- #
# Resolved closure: the existing refusal gains the near-miss hint
# --------------------------------------------------------------------------- #


def test_resolved_deck_near_miss_is_refused_naming_the_source(tmp_path):
    with pytest.raises(sim.SimError) as exc:
        _validate(tmp_path, _RESOLVED, "clkhi")
    message = str(exc.value)
    assert "'clkhi'" in message and "names no element and no .param" in message
    assert "did you mean 'vclkhi'?" in message
    assert "type letter" in message


def test_near_miss_source_in_a_resolved_include_is_named(tmp_path):
    (tmp_path / "rails.sp").write_text("Vclkhi clk 0 dc 1\n")
    with pytest.raises(sim.SimError, match="did you mean 'vclkhi'"):
        _validate(tmp_path, ".include rails.sp\nR1 clk 0 1k\n", "clkhi")


def test_near_miss_with_a_different_type_letter_is_named(tmp_path):
    with pytest.raises(sim.SimError, match="did you mean 'vclkhi'"):
        _validate(tmp_path, _RESOLVED, "iclkhi")


def test_resolved_key_with_no_near_miss_keeps_the_plain_refusal(tmp_path):
    with pytest.raises(sim.SimError) as exc:
        _validate(tmp_path, "Vdd vdd 0 dc 1\nR1 vdd 0 1k\n", "absent")
    assert "did you mean" not in str(exc.value)


def test_key_naming_an_element_is_never_a_near_miss(tmp_path):
    assert _validate(tmp_path, _RESOLVED, "VCLKHI") == []


# --------------------------------------------------------------------------- #
# Unresolved closure: accepted, with a report-level warning
# --------------------------------------------------------------------------- #


def test_unresolved_closure_near_miss_is_accepted_with_a_warning(tmp_path):
    (warning,) = _validate(tmp_path, _UNRESOLVED, "clkhi")
    assert warning["severity"] == "warning"
    assert warning["code"] == _CODE
    assert warning["key"] == "clkhi"
    assert warning["candidates"] == ["vclkhi"]
    message = warning["message"]
    assert "'clkhi'" in message and "'vclkhi'" in message
    assert "could not be resolved" in message
    assert "type letter" in message


def test_unresolved_closure_without_a_near_miss_emits_no_warning(tmp_path):
    assert _validate(tmp_path, ".include missing.spice\nR1 a 0 1k\n", "vsupply") == []


def test_unresolved_closure_key_naming_a_readable_source_emits_no_warning(tmp_path):
    assert (
        _validate(tmp_path, ".include missing.spice\nVclkhi clk 0 1\n", "VCLKHI") == []
    )


def test_unresolved_closure_near_miss_in_a_readable_include_is_warned(tmp_path):
    """Every reference the walk can read counts, so a near-miss sitting behind
    an unresolvable reference is still seen."""
    (tmp_path / "rails.sp").write_text("Vclkhi clk 0 dc 1\n")
    body = ".include missing.spice\n.include rails.sp\nR1 clk 0 1k\n"
    (warning,) = _validate(tmp_path, body, "clkhi")
    assert warning["code"] == _CODE
    assert warning["candidates"] == ["vclkhi"]


def test_unresolved_closure_near_miss_with_a_different_type_letter(tmp_path):
    (warning,) = _validate(
        tmp_path, ".include missing.spice\nVclkhi clk 0 1\n", "iclkhi"
    )
    assert warning["candidates"] == ["vclkhi"]


# --------------------------------------------------------------------------- #
# Report level: `--dry-run` and a real run both carry the warning
# --------------------------------------------------------------------------- #


def test_near_miss_warning_is_in_the_dry_run_report(tmp_path, monkeypatch):
    decks = _capture_decks(monkeypatch)
    report = sim.run_sim(str(_request(tmp_path, _UNRESOLVED, "clkhi")), dry_run=True)
    assert report["dry_run"] is True and report["status"] == "valid"
    (warning,) = _report_warnings(report)
    assert warning["severity"] == "warning"
    assert "'clkhi'" in warning["message"] and "'vclkhi'" in warning["message"]
    assert decks == []


def test_near_miss_warning_is_in_the_local_run_report(tmp_path, monkeypatch):
    _capture_decks(monkeypatch)
    report = sim.run_sim(str(_request(tmp_path, _UNRESOLVED, "clkhi")))
    (warning,) = _report_warnings(report)
    assert warning["severity"] == "warning"
    assert report["corners"], "the request is accepted, not refused"


def test_resolved_near_miss_fails_the_request_before_any_run(tmp_path, monkeypatch):
    decks = _capture_decks(monkeypatch)
    with pytest.raises(sim.SimError, match="did you mean 'vclkhi'"):
        sim.run_sim(str(_request(tmp_path, _RESOLVED, "clkhi")))
    assert decks == []


def test_dry_run_without_a_near_miss_has_no_warning(tmp_path, monkeypatch):
    _capture_decks(monkeypatch)
    body = ".include missing.spice\nR1 a 0 1k\n"
    report = sim.run_sim(str(_request(tmp_path, body, "vsupply")), dry_run=True)
    assert _report_warnings(report) == []


def test_near_miss_code_is_selectable():
    assert _CODE in sim.DIAGNOSTIC_CODES

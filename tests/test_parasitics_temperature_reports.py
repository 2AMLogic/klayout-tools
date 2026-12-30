"""Parasitic resistance at a requested temperature (issue #12122): what the
reports say and check, through ``--check``, ``--dry-run``, several tops and the
merged runset route. The fixtures are ``test_parasitics_temperature``'s.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.extract import check_extract_report, rerun_extract_report
from klayout_tools.parasitics_temperature import ResistanceTemperature
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from klayout_tools.pex_report_check import TEMPCO_FILE_FIELD, check_pex_report
from test_extract import _write_gds
from test_extract_runset import fake_klayout as fake_klayout
from test_parasitics_file_pex import _cards as _merged_cards
from test_parasitics_file_pex import _extract_only
from test_parasitics_file_pex import wiring_runset as wiring_runset
from test_parasitics_temperature import (
    _extract,
    _gds,
    _pex,
    _tempco,
    _unit_sheet_file,
)
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request
from test_pex_multi_top_runs import _PROMOTED_TAP_LABELS


def _assert_one_temperature_warning(report):
    held = report["extraction"]["resistance_temperature"]["held_at_reference"]
    warnings = [w for w in report.get("warnings", []) if "resistance temperature:" in w]
    assert len(warnings) == 1
    assert held and all(role in warnings[0] for role in held)


def _row(result: dict, field: str) -> dict:
    (row,) = [check for check in result["checks"] if check["field"] == field]
    return row


def test_extract_check_verifies_the_file_and_reruns_at_the_temperature(tmp_path):
    (tmp_path / ".git").mkdir()
    report = tmp_path / "extract.json"
    request = ResistanceTemperature(str(_tempco(tmp_path)), 75)
    report.write_text(
        json.dumps(
            _extract(tmp_path, resistance_graph=False, resistance_temperature=request)
        )
    )
    field = "parasitics.resistance_temperature.coefficient_file.sha256"
    assert check_extract_report(str(report))["status"] == "match"
    assert rerun_extract_report(str(report))["status"] == "match"

    _tempco(tmp_path, {"poly": {"tc1_per_c": 0.001}})
    edited = check_extract_report(str(report))
    assert edited["status"] == "drifted"
    assert _row(edited, field)["match"] is False


def test_pex_check_verifies_the_file(tmp_path):
    (tmp_path / ".git").mkdir()
    request = ResistanceTemperature(str(_tempco(tmp_path)), 75)
    report = tmp_path / "pex.json"
    result = _pex(tmp_path, resistance_temperature=request)
    _assert_one_temperature_warning(result)
    report.write_text(json.dumps(result))
    assert check_pex_report(str(report))["status"] == "match"

    (tmp_path / "tc.json").unlink()
    missing = check_pex_report(str(report))
    assert missing["status"] == "drifted"
    assert _row(missing, TEMPCO_FILE_FIELD)["actual"] is None


def test_dry_run_reports_the_treatment_and_refuses_what_a_run_would(tmp_path):
    request = ResistanceTemperature(str(_tempco(tmp_path)), 75)
    kwargs = {"extract_only": True, "resistance_temperature": request}
    report = run_pex_dry_run(_gds(tmp_path), [], "gf180mcu", **kwargs)
    assert report["resistance_temperature"]["applied_temperature_c"] == 75.0
    assert "cuts[0]" in report["resistance_temperature"]["held_at_reference"]
    (warning,) = report["warnings"]
    assert "cuts[0]" in warning
    _tempco(tmp_path, {"nope": {"tc1_per_c": 0.001}})
    with pytest.raises(PexError, match="does not model"):
        run_pex_dry_run(_gds(tmp_path), [], "gf180mcu", **kwargs)


def test_every_top_reports_the_temperature(tmp_path, monkeypatch):
    """Two tops, and a pin mismatch on the second so no extracted leg has to
    simulate: the combined block and each ``tops[]`` block carry the field."""
    layout = _write_gds(
        _make_two_top_resistor_layout(second_taps=_PROMOTED_TAP_LABELS),
        tmp_path / "two.gds",
    )
    schematic = {"corners": [], "corner_count": 0, "measurements": []}
    monkeypatch.setattr("klayout_tools.pex.run_sim", lambda *_a, **_k: schematic)
    roles = {"poly": {"tc1_per_c": 0.001}}
    report = run_pex(
        layout,
        [str(_two_top_request(tmp_path))],
        "sky130",
        top=["RESA", "RESB"],
        output=str(tmp_path / "two.spice"),
        artifacts_dir=str(tmp_path / "art"),
        resistance_temperature=ResistanceTemperature(str(_tempco(tmp_path, roles)), 75),
    )
    _assert_one_temperature_warning(report)
    blocks = [report["extraction"], *(top["extraction"] for top in report["tops"])]
    assert [b["resistance_temperature"]["applied_temperature_c"] for b in blocks] == [
        75.0,
        75.0,
        75.0,
    ]


def test_merged_runset_route_prices_its_cards_at_the_temperature(
    tmp_path, fake_klayout, wiring_runset
):
    """The made-up process of ``test_parasitics_file_pex``: its drain net is
    one ohm of metal0 at the reference temperature."""
    roles = {"metals[0]": {"tc1_per_c": 0.004}}
    request = ResistanceTemperature(str(_tempco(tmp_path, roles)), 75)
    report = _extract_only(tmp_path, runset_engine=True, resistance_temperature=request)
    _assert_one_temperature_warning(report)
    block = report["extraction"]["resistance_temperature"]
    assert block["applied_temperature_c"] == 75.0
    text = (tmp_path / "out.spice").read_text()
    assert "resistance evaluated at 75 C (reference 25 C)" in text
    assert _merged_cards(text, "R")["D"] == pytest.approx(1.0 * 1.2, rel=1e-5)


def test_load_solve_voltages_follow_the_temperature(tmp_path):
    """``--load-solve`` (#12099) solves from the re-priced values, its via
    included: 1 mA through the 4.5 ohm cut, raised by half at 75 C."""
    pad = {"name": "pad", "layer": "metal0", "edge": "left", "voltage_v": 0.0}
    load = {"name": "load", "layer": "metal1", "box": [2.0, 0, 2.2, 0.2]}
    case = tmp_path / "case.json"
    case.write_text(
        json.dumps(
            {"net": "S", "ports": [pad], "loads": [load | {"current_into_net_a": 1e-3}]}
        )
    )
    options = {
        "parasitics_file": str(_unit_sheet_file(tmp_path)),
        "load_solve": str(case),
    }
    cuts = {"cuts[0]": {"tc1_per_c": 0.01}}
    request = ResistanceTemperature(str(_tempco(tmp_path, cuts)), 75)

    cold = _extract(tmp_path, "cold", **options)
    hot = _extract(tmp_path, "hot", resistance_temperature=request, **options)

    volts = [r["load_solve"]["terminals"][0]["voltage_v"] for r in (cold, hot)]
    assert volts[1] - volts[0] == pytest.approx(1e-3 * 4.5 * 0.5, rel=1e-6)

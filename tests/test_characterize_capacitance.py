"""The report and the `.lib` header state where pin capacitance was measured
(issue #11919).

The simulator is stubbed: `sim.run_sim` answers each leg's measurement names
with fixed values, so these run end to end without ngspice.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools import characterize, sim
from test_characterize import _inverter_request, _plan_for, _write_request

GRID = {
    "input_transition_ns": [0.02, 0.08, 0.2],
    "output_load_pf": [0.005, 0.03],
}
STATED = "input transition 0.02 ns, output load 0.005 pF."


@pytest.fixture(autouse=True)
def _stub_run_sim(monkeypatch):
    def value(name: str) -> float:
        if name.endswith("_qcr"):
            return 2e-15
        if name.endswith("_qcf"):
            return -2e-15
        return 1e-10

    def fake(path, **_kwargs):
        with open(path, encoding="utf-8") as handle:
            request = json.load(handle)
        measurements = [
            {"name": m["name"], "value": value(m["name"])}
            for m in request["measurements"]
        ]
        return {
            "corners": [
                {
                    "corner_id": "c0",
                    "status": "pass",
                    "runtime_s": 1.0,
                    "measurements": measurements,
                }
            ],
            "environment": {},
        }

    monkeypatch.setattr(sim, "run_sim", fake)


def _cell(tmp_path: Path, declared: float | None) -> dict:
    """The inverter cell, its input capacitance declared or left to be measured."""
    cell = _inverter_request(tmp_path)["cell"]
    pin = cell["pins"][0]
    del pin["capacitance_pf"]
    if declared is not None:
        pin["capacitance_pf"] = declared
    return cell


def _nand_cell(tmp_path: Path, declared_a: float) -> dict:
    cell = _cell(tmp_path, None)
    cell["name"] = "nand2_demo"
    cell["pins"] = [
        {"name": "A", "direction": "input", "capacitance_pf": declared_a},
        {"name": "B", "direction": "input"},
        {"name": "Y", "direction": "output", "function": "!(A&B)"},
    ]
    return cell


def _run(tmp_path: Path, request: dict) -> tuple[dict, str]:
    path = _write_request(tmp_path, request)
    report = characterize.run_characterize(str(path), backend="local")
    return report, Path(report["liberty"]["path"]).read_text(encoding="utf-8")


def _comment_attribute(lib_text: str) -> str:
    return re.search(r'^  comment : "(.*)";$', lib_text, re.MULTILINE).group(1)


def test_report_and_header_state_the_point_on_a_multi_point_grid(tmp_path):
    request = _inverter_request(tmp_path, cell=_cell(tmp_path, None), grid=GRID)
    report, text = _run(tmp_path, request)

    assert report["pin_capacitance_probe"] == {
        "input_transition_ns": 0.02,
        "output_load_pf": 0.005,
    }
    assert report["cell"]["pins"][0]["capacitance_source"] == "measured"
    # The `comment` attribute carries it, so a reader that drops the C-style
    # banner still has it; the banner has it too.
    assert STATED in _comment_attribute(text)
    assert STATED in text.split("*/")[0]
    assert "not measured" not in text


@pytest.mark.parametrize("first_slew", [0.01, 0.05])
def test_the_stated_transition_follows_the_first_grid_slew(tmp_path, first_slew):
    """Requests differing only in `index_1[0]` state different points."""
    grid = {**GRID, "input_transition_ns": [first_slew, 0.08, 0.2]}
    request = _inverter_request(tmp_path, cell=_cell(tmp_path, None), grid=grid)
    report, text = _run(tmp_path, request)

    assert report["pin_capacitance_probe"]["input_transition_ns"] == first_slew
    assert f"input transition {first_slew} ns," in _comment_attribute(text)


def test_the_stated_point_is_the_one_the_deck_probes(tmp_path):
    """The report speaks in grid terms; the deck applies the ramp and load that
    those terms mean under the request's own thresholds."""
    thresholds = {
        "slew_lower_threshold_pct_rise": 30,
        "slew_upper_threshold_pct_rise": 70,
        "slew_derate_from_library": 0.5,
    }
    request = _inverter_request(tmp_path, grid=GRID, thresholds=thresholds)
    plan, resolved = _plan_for(tmp_path, request)
    report, _ = _run(tmp_path, request)

    stated = report["pin_capacitance_probe"]
    assert stated["input_transition_ns"] == 0.02
    (probe,) = plan["cap_points"]
    assert probe["ramp_ns"] == characterize._ramp_ns(
        stated["input_transition_ns"], resolved["thresholds"]
    )
    assert probe["ramp_ns"] == pytest.approx(0.1)  # 0.02 / 0.5 / 0.4
    assert probe["output_load_pf"] == stated["output_load_pf"]


def test_an_all_declared_library_claims_no_measurement(tmp_path):
    request = _inverter_request(tmp_path, cell=_cell(tmp_path, 0.002), grid=GRID)
    report, text = _run(tmp_path, request)

    assert "measured" not in text
    pin = report["cell"]["pins"][0]
    assert pin["capacitance_source"] == "declared"
    # The measurement stays auditable, and the report still says where it was.
    assert pin["measured_capacitance_pf"] > 0
    assert report["pin_capacitance_probe"]["input_transition_ns"] == 0.02


def test_declared_pins_are_named_as_not_measured(tmp_path):
    request = _inverter_request(tmp_path, grid=GRID)
    del request["cell"]
    request["cells"] = [_cell(tmp_path, None), _nand_cell(tmp_path, 0.004)]
    report, text = _run(tmp_path, request)

    comment = _comment_attribute(text)
    assert STATED in comment
    assert comment.endswith("Declared by the request, not measured: nand2_demo/A.")
    assert report["pin_capacitance_probe"]["output_load_pf"] == 0.005
    sources = {
        f"{entry['cell']['name']}/{pin['name']}": pin["capacitance_source"]
        for entry in report["cells"]
        for pin in entry["cell"]["pins"]
    }
    assert sources["nand2_demo/A"] == "declared"
    assert sources["nand2_demo/B"] == sources["inv_demo/A"] == "measured"

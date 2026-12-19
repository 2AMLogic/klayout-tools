"""LVS rejects unknown request keys before issuing a comparison verdict."""

import json

import pytest

from klayout_tools.cli import main


@pytest.fixture
def resistor_request(tmp_path):
    (tmp_path / ".git").mkdir()
    spice = ".SUBCKT top A B\nR1 A B 1k\n.ENDS top\n"
    for name in ("layout.spice", "reference.spice"):
        (tmp_path / name).write_text(spice)
    return {
        "schema": "klt.lvs.request/1",
        "engine": "klayout",
        "layout": {"netlist": "layout.spice", "top": "top"},
        "reference": {"netlist": "reference.spice", "top": "top"},
    }


@pytest.mark.parametrize(
    ("section", "unknown", "value", "known"),
    [
        (None, "hintz", {"short_nets": {"nets": [["A", "B"]]}}, "hints"),
        ("layout", "deckk", "sky130", "deck"),
        ("reference", "topp", "top", "top"),
        ("options", "combine_devicess", True, "combine_devices"),
        ("hints", "short_netz", {"nets": [["A", "B"]]}, "short_nets"),
        ("hints", "schema", "klt.lvs.request/1", "short_nets"),
    ],
)
@pytest.mark.parametrize("engine", ["klayout", "klayout-runset"])
def test_unknown_field_is_an_application_error(
    tmp_path, capsys, resistor_request, section, unknown, value, known, engine
):
    resistor_request["engine"] = engine
    target = (
        resistor_request
        if section is None
        else resistor_request.setdefault(section, {})
    )
    target[unknown] = value
    path = tmp_path / "request.json"
    path.write_text(json.dumps(resistor_request))

    assert main(["lvs", str(path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "lvs"
    location = "request document" if section is None else f"request.{section}"
    prefix = f"unknown field(s) in `klt lvs` {location}: {unknown} -- known fields: "
    assert error["message"].startswith(prefix)
    assert known in error["message"].removeprefix(prefix).split(", ")


def test_known_short_nets_changes_verdict(tmp_path, capsys, resistor_request):
    path = tmp_path / "request.json"
    path.write_text(json.dumps(resistor_request))
    args = ["lvs", str(path), "--format", "json"]

    assert main(args) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["status"] == "match"

    report_path = tmp_path / "report.json"
    report_path.write_text(output)
    assert (
        main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    resistor_request["hints"] = {"short_nets": {"nets": [["A", "B"]]}}
    path.write_text(json.dumps(resistor_request))
    assert main(args) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "mismatch"
    (warning,) = [
        entry
        for entry in report["mismatches"]
        if entry["category"] == "hints.short_nets_applied"
    ]
    assert warning["severity"] == "warning"

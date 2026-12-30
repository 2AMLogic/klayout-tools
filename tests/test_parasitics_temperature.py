"""Parasitic resistance at a requested temperature (issue #12122):
``--resistance-temperature-c`` with ``--resistance-tempco-file`` on
``klt extract --parasitics`` and ``klt pex``.

The mixed-layer fixture is one gf180mcu net of 20 squares of Metal1 and 10
squares of Metal2 joined by one Via1. With 1 ohm/sq from a
``--parasitics-file`` the two layers contribute 20 and 10 ohm at 25 degrees C,
beside the curated 4.5 ohm cut: 34.5 ohm in series, 38 ohm at 75 degrees C and
31 ohm at -25 degrees C for synthetic coefficients of 0.001 (on the 10 ohm) and
0.003 per degree C (on the 20 ohm).

The reduced-network half is in ``test_parasitics_temperature_network.py``;
``--check``, ``--dry-run``, several tops and the merged runset route are in
``test_parasitics_temperature_reports.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.cli import main
from klayout_tools.extract import (
    ExtractError,
    run_extract,
)
from klayout_tools.parasitics_temperature import ResistanceTemperature
from klayout_tools.pex import PexError, run_pex
from test_extract import _write_gds

#: temperature -> (series R with the cut, sheet-only R of the written star)
SERIES_OHM = {25.0: (34.5, 30.0), 75.0: (38.0, 33.5), -25.0: (31.0, 26.5)}

COEFFICIENTS = {"metals[0]": {"tc1_per_c": 0.003}, "metals[1]": {"tc1_per_c": 0.001}}


def _mixed_layout() -> kdb.Layout:
    """Net ``S``: Metal1 0..4 um (20 squares) and Metal2 2..4 um (10 squares),
    one Via1 at the shared end, terminals at a Contact and a Via2."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    for layer, box in (
        (34, (0, 0, 4000, 200)),  # Metal1
        (36, (2000, 0, 4000, 200)),  # Metal2
        (33, (0, 0, 200, 200)),  # Contact: a terminal
        (35, (3800, 0, 4000, 200)),  # Via1: the landing
        (38, (2000, 0, 2200, 200)),  # Via2: a terminal
    ):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(*box))
    top.shapes(layout.layer(34, 10)).insert(kdb.Text("S", kdb.Trans(1000, 100)))
    return layout


def _tempco(tmp_path: Path, roles: dict | None = None, name: str = "tc.json") -> Path:
    document = {
        "reference_temperature_c": 25,
        "roles": COEFFICIENTS if roles is None else roles,
    }
    return write_file(tmp_path, document, name)


def _unit_sheet_file(tmp_path: Path) -> Path:
    document = curated_document("gf180mcu")
    for metal in document["metals"]:
        metal["sheet_res_ohm_sq"] = 1.0
    return write_file(tmp_path, document)


def _gds(tmp_path: Path) -> str:
    """Written once per test: a GDS stream carries timestamps, so a second
    write would change the input hash two reports are compared on."""
    path = tmp_path / "mixed.gds"
    return str(path) if path.exists() else _write_gds(_mixed_layout(), path)


def _extract(tmp_path: Path, label: str = "out", **kwargs) -> dict:
    kwargs.setdefault("resistance_graph", True)
    return run_extract(
        _gds(tmp_path),
        "gf180mcu",
        output=str(tmp_path / f"{label}.spice"),
        parasitics=True,
        **kwargs,
    )


def _pex(tmp_path: Path, label: str = "pex", **kwargs) -> dict:
    kwargs.setdefault("resistance_graph", True)
    return run_pex(
        _gds(tmp_path),
        [],
        "gf180mcu",
        output=str(tmp_path / f"{label}.spice"),
        artifacts_dir=str(tmp_path / f"art_{label}"),
        extract_only=True,
        **kwargs,
    )


def _cards(path: Path, prefix: str) -> list[list[str]]:
    lines = path.read_text().splitlines()
    return [line.split() for line in lines if line.startswith(prefix)]


def _net_resistor(path: Path) -> float:
    (card,) = _cards(path, "RS ")
    return float(card[3])


def _cli_flags(tempco: Path, temperature: float) -> list[str]:
    return [
        "--resistance-tempco-file",
        str(tempco),
        f"--resistance-temperature-c={temperature}",
    ]


# --------------------------------------------------------------------------- #
# Both commands, at the reference temperature and either side of it
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("temperature", list(SERIES_OHM))
def test_extract_command_evaluates_each_layer_at_the_temperature(
    tmp_path, capsys, temperature
):
    series, sheet_only = SERIES_OHM[temperature]
    out = tmp_path / "cli.spice"
    code = main(
        [
            "extract",
            _gds(tmp_path),
            "--deck",
            "gf180mcu",
            "--parasitics",
            "--parasitics-file",
            str(_unit_sheet_file(tmp_path)),
            "--resistance-graph",
            "--output",
            str(out),
            "--format",
            "json",
            *_cli_flags(_tempco(tmp_path), temperature),
        ]
    )
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    (net,) = report["parasitics"]["nets"]
    assert net["resistance_graph"]["pair_resistance_ohm"][0][1] == pytest.approx(
        series, rel=1e-9
    )
    # The written star carries no cut resistance, with or without the feature.
    assert net["resistance_ohm"] == pytest.approx(sheet_only, rel=1e-6)
    assert _net_resistor(out) == pytest.approx(sheet_only, rel=1e-6)

    block = report["parasitics"]["resistance_temperature"]
    assert block["reference_temperature_c"] == 25.0
    assert block["applied_temperature_c"] == temperature
    assert block["coefficient_file"]["name"] == "tc.json"
    assert (
        block["coefficient_file"]["sha256"]
        == hashlib.sha256((tmp_path / "tc.json").read_bytes()).hexdigest()
    )
    assert f"evaluated at {temperature:g} C (reference 25 C)" in out.read_text()


@pytest.mark.parametrize("temperature", list(SERIES_OHM))
def test_pex_command_writes_the_series_resistance_at_the_temperature(
    tmp_path, capsys, temperature
):
    series, _ = SERIES_OHM[temperature]
    out = tmp_path / "cli.spice"
    code = main(
        [
            "pex",
            _gds(tmp_path),
            "--deck",
            "gf180mcu",
            "--extract-only",
            "--parasitics-file",
            str(_unit_sheet_file(tmp_path)),
            "--resistance-graph",
            "--output",
            str(out),
            "--outdir",
            str(tmp_path / "art"),
            "--format",
            "json",
            *_cli_flags(_tempco(tmp_path), temperature),
        ]
    )
    assert code == 4  # `--extract-only` measures nothing: "not_checked"
    report = json.loads(capsys.readouterr().out)
    block = report["extraction"]["resistance_temperature"]
    assert block["applied_temperature_c"] == temperature
    assert _net_resistor(out) == pytest.approx(series, rel=1e-9)


def test_missing_cut_coefficient_is_held_and_reported_as_such(tmp_path):
    """The report's treatment of the unnamed cut matches the result: 4.5 ohm
    at 75 degrees C without a coefficient, 4.95 ohm with 0.002 per degree."""
    held = _extract(
        tmp_path,
        "held",
        parasitics_file=str(_unit_sheet_file(tmp_path)),
        resistance_temperature=ResistanceTemperature(str(_tempco(tmp_path)), 75),
    )
    block = held["parasitics"]["resistance_temperature"]
    rows = {row["role"]: row for row in block["roles"]}
    assert rows["cuts[0]"]["cut_name"] == "m2c"
    assert rows["cuts[0]"]["treatment"] == "held_at_reference"
    assert rows["cuts[0]"]["tc1_per_c"] is None
    assert rows["cuts[0]"]["resistance"] == 4.5
    assert {"cuts[0]", "poly_contact", "diffusion_contacts.nfet_sd"} <= set(
        block["held_at_reference"]
    )
    assert any("cuts[0]" in warning for warning in held["warnings"])
    (net,) = held["parasitics"]["nets"]
    pair = net["resistance_graph"]["pair_resistance_ohm"][0][1]
    assert pair == pytest.approx(20 * 1.15 + 10 * 1.05 + 4.5, rel=1e-9)

    roles = {**COEFFICIENTS, "cuts[0]": {"tc1_per_c": 0.002}}
    named = _extract(
        tmp_path,
        "named",
        parasitics_file=str(_unit_sheet_file(tmp_path)),
        resistance_temperature=ResistanceTemperature(
            str(_tempco(tmp_path, roles, "cut.json")), 75
        ),
    )
    block = named["parasitics"]["resistance_temperature"]
    assert "cuts[0]" not in block["held_at_reference"]
    (net,) = named["parasitics"]["nets"]
    pair = net["resistance_graph"]["pair_resistance_ohm"][0][1]
    assert pair == pytest.approx(20 * 1.15 + 10 * 1.05 + 4.5 * 1.1, rel=1e-9)


def test_quadratic_term_and_the_curated_table(tmp_path):
    """Caller coefficients apply to gf180mcu's own values, no file needed:
    Metal1 0.09 ohm/sq x (1 + 0.003*50 + 1e-5*2500)."""
    roles = {"metals[0]": {"tc1_per_c": 0.003, "tc2_per_c2": 1e-5}}
    report = _extract(
        tmp_path,
        resistance_temperature=ResistanceTemperature(str(_tempco(tmp_path, roles)), 75),
    )
    (net,) = report["parasitics"]["nets"]
    assert net["resistance_graph"]["pair_resistance_ohm"][0][1] == pytest.approx(
        20 * 0.09 * 1.175 + 10 * 0.09 + 4.5, rel=1e-9
    )


# --------------------------------------------------------------------------- #
# Nothing else moves
# --------------------------------------------------------------------------- #


def _without_temperature(report: dict) -> dict:
    report = json.loads(json.dumps(report))
    for key in ("netlist_path", "netlist_sha256", "timing", "warnings"):
        report.pop(key, None)
    report["parasitics"].pop("resistance_temperature", None)
    return report


@pytest.mark.parametrize("corner", ["nominal", "hrhc", "lrlc"])
def test_reference_temperature_reproduces_the_selected_corner(tmp_path, corner):
    options = {"parasitic_corner": corner}
    base = _extract(tmp_path, "base", deck_options=options)
    at_ref = _extract(
        tmp_path,
        "ref",
        deck_options=options,
        resistance_temperature=ResistanceTemperature(str(_tempco(tmp_path)), 25),
    )
    assert "resistance_temperature" not in base["parasitics"]
    assert _without_temperature(at_ref) == _without_temperature(base)
    header = "* parasitic resistance evaluated at 25 C"
    kept = [
        line
        for line in (tmp_path / "ref.spice").read_text().splitlines()
        if not line.startswith(header)
    ]
    assert kept == (tmp_path / "base.spice").read_text().splitlines()


def test_only_resistance_changes_away_from_the_reference(tmp_path):
    base = _extract(tmp_path, "base")
    hot = _extract(
        tmp_path,
        "hot",
        resistance_temperature=ResistanceTemperature(str(_tempco(tmp_path)), 125),
    )
    (base_net,), (hot_net,) = base["parasitics"]["nets"], hot["parasitics"]["nets"]
    assert hot_net["capacitance_ff"] == base_net["capacitance_ff"]
    assert hot_net["resistance_ohm"] > base_net["resistance_ohm"]
    assert hot["devices"] == base["devices"]
    assert _cards(tmp_path / "hot.spice", "C") == _cards(tmp_path / "base.spice", "C")


# --------------------------------------------------------------------------- #
# Refusals name what to fix
# --------------------------------------------------------------------------- #


def _document(**override) -> dict:
    return {"reference_temperature_c": 25, "roles": COEFFICIENTS, **override}


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"roles": COEFFICIENTS}, "missing key"),
        (_document(reference_temperature_c="25"), "reference_temperature_c must be"),
        (_document(reference_temperature_c=500), "from -55 to 200"),
        (_document(roles={}), "non-empty object"),
        (_document(extra=1), "unknown key"),
        (_document(roles={"metal1": {"tc1_per_c": 0.001}}), "does not model"),
        (_document(roles={"metals[9]": {"tc1_per_c": 0.001}}), "does not model"),
        (_document(roles={"poly": {}}), "missing key 'tc1_per_c'"),
        (_document(roles={"poly": {"tc1_per_c": "x"}}), "finite number"),
        (_document(roles={"poly": {"tc1_per_c": True}}), "finite number"),
        (_document(roles={"poly": {"tc1_per_c": 0, "tc3": 1}}), "unknown key"),
        (_document(roles={"poly": {"tc1_per_c": -0.03}}), "nonphysical resistance"),
        (_document(roles={"poly": {"tc1_per_c": 1e308}}), "nonphysical resistance"),
    ],
)
def test_a_bad_coefficient_file_is_refused(tmp_path, document, message):
    tempco = write_file(tmp_path, document, "tc.json")
    with pytest.raises(ExtractError, match=message) as caught:
        _extract(
            tmp_path,
            resistance_temperature=ResistanceTemperature(str(tempco), 75),
        )
    assert "--resistance-tempco-file" in str(caught.value)
    assert not (tmp_path / "out.spice").exists()


@pytest.mark.parametrize("temperature", [-55.5, 201.0, float("nan"), float("inf")])
def test_a_temperature_outside_the_range_is_refused(tmp_path, temperature):
    request = ResistanceTemperature(str(_tempco(tmp_path)), temperature)
    with pytest.raises(ExtractError, match="from -55 to 200 degrees C"):
        _extract(tmp_path, resistance_temperature=request)


def test_unusable_requests_are_refused(tmp_path):
    tempco = str(_tempco(tmp_path))
    for request in (
        ResistanceTemperature(tempco, None),
        ResistanceTemperature(None, 75),
    ):
        with pytest.raises(ExtractError, match="must be given together"):
            _extract(tmp_path, resistance_temperature=request)
    with pytest.raises(ExtractError, match="file not found"):
        _extract(
            tmp_path,
            resistance_temperature=ResistanceTemperature("absent.json", 75),
        )
    request = ResistanceTemperature(tempco, 75)
    with pytest.raises(ExtractError, match="--resistance-graph-r-cut cannot"):
        _extract(
            tmp_path,
            resistance_graph_r_cut_ohm=0.0,
            resistance_temperature=request,
        )
    with pytest.raises(ExtractError, match="require --parasitics"):
        run_extract(_gds(tmp_path), "gf180mcu", resistance_temperature=request)
    with pytest.raises(PexError, match="must be given together"):
        _pex(tmp_path, resistance_temperature=ResistanceTemperature(tempco, None))


@pytest.mark.parametrize(
    "flags",
    [["--resistance-temperature-c", "75"], ["--resistance-tempco-file", "tc.json"]],
)
def test_cli_without_parasitics_is_a_usage_error(tmp_path, capsys, flags):
    code = main(["extract", _gds(tmp_path), "--deck", "gf180mcu", *flags])
    assert code == 2
    assert "require --parasitics" in capsys.readouterr().err


def test_runset_and_batch_routes_refuse_by_name(tmp_path, capsys):
    request = ResistanceTemperature(str(_tempco(tmp_path)), 75)
    with pytest.raises(ExtractError, match="--resistance-temperature-c"):
        run_extract(
            _gds(tmp_path),
            None,
            engine="klayout-runset",
            deck_file="pdk.lvs",
            resistance_temperature=request,
        )
    document = {
        "schema": "klt.extract.request/1",
        "file": _gds(tmp_path),
        "deck": "gf180mcu",
        "parasitics": True,
        "resistance_temperature_c": 75,
        "resistance_tempco_file": "tc.json",
    }
    path = write_file(tmp_path, document, "request.json")
    assert main(["extract", str(path), "--backend", "batch"]) != 0
    assert "resistance_tempco_file cannot be used" in capsys.readouterr().err


def test_request_document_resolves_the_file_beside_itself(tmp_path, capsys):
    _tempco(tmp_path)
    document = {
        "schema": "klt.extract.request/1",
        "file": Path(_gds(tmp_path)).name,
        "deck": "gf180mcu",
        "parasitics": True,
        "output": "request.spice",
        "resistance_temperature_c": 75,
        "resistance_tempco_file": "tc.json",
    }
    path = write_file(tmp_path, document, "request.json")
    assert main(["extract", str(path), "--format", "json"]) == 0
    block = json.loads(capsys.readouterr().out)["parasitics"]["resistance_temperature"]
    assert block["applied_temperature_c"] == 75.0

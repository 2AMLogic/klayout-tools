"""Resistance-temperature regressions at CLI submission and artifact boundaries."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.port_network import extract as extract_rail
from helpers.port_network import rail_layout
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.parasitics_temperature import ResistanceTemperature
from test_extract import _make_subcircuit_slice_layout, _write_gds
from test_extract_resistance_ports import EAST, WEST
from test_parasitics_temperature import (
    _cli_flags,
    _gds,
    _mixed_layout,
    _tempco,
    _unit_sheet_file,
)
from test_parasitics_temperature_network import _strapped_layout
from test_pex import _async_inputs
from test_pex import resistor_layout as resistor_layout
from test_pex_async_device_only import _cli_submit, _fake_leg_sim


@pytest.mark.parametrize("verb", ["extract", "pex"])
@pytest.mark.parametrize("overflow", ["layer", "net", "layout"])
def test_resistance_overflow_preserves_existing_output(
    tmp_path, capsys, verb, overflow
):
    layout = _mixed_layout()
    roles = {"metals[0]": {"tc1_per_c": 1e307}}
    if overflow == "net":
        # 20 * 6e306 + 10 * 8e306: each layer fits, their sum does not.
        roles = {"metals[0]": {"tc1_per_c": 6e306}, "metals[1]": {"tc1_per_c": 8e306}}
    if overflow == "layout":
        # Two independent labelled strips, each with a finite 1e308 ohm.
        roles = {"metals[0]": {"tc1_per_c": 5e306}}
        top = layout.top_cell()
        top.shapes(layout.layer(34, 0)).insert(kdb.Box(0, 2000, 4000, 2200))
        top.shapes(layout.layer(34, 10)).insert(kdb.Text("T", kdb.Trans(1000, 2100)))
    gds = _write_gds(layout, tmp_path / "block.gds")
    output = tmp_path / "out.spice"
    output.write_text("previous valid deck\n")
    flags = ["--parasitics"] if verb == "extract" else ["--extract-only"]
    if overflow == "net":
        flags.append("--resistance-graph")
    code = main(
        [
            verb,
            gds,
            "--deck",
            "gf180mcu",
            *flags,
            "--parasitics-file",
            str(_unit_sheet_file(tmp_path)),
            *_cli_flags(_tempco(tmp_path, roles), 26),
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )
    assert code == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "resistance" in message and "net " in message
    assert "'S'" in message or "'T'" in message
    assert output.read_text() == "previous valid deck\n"


@pytest.mark.parametrize("request_document", [False, True])
@pytest.mark.parametrize(
    "fields",
    [
        {"resistance_temperature_c": 0},
        {"resistance_tempco_file": "tc.json"},
        {"resistance_temperature_c": 75, "resistance_tempco_file": "tc.json"},
    ],
)
def test_batch_refuses_either_temperature_option_before_submission(
    tmp_path, monkeypatch, capsys, fields, request_document
):
    def unexpected(*args, **kwargs):
        pytest.fail("batch extraction was reached")

    monkeypatch.setattr("klayout_tools.extract_batch.run_extract_batch", unexpected)
    if request_document:
        doc = tmp_path / "request.json"
        doc.write_text(
            json.dumps(
                {"file": "block.gds", "deck": "gf180mcu", "parasitics": True, **fields}
            )
        )
        args = [str(doc)]
    else:
        args = ["block.gds", "--deck", "gf180mcu", "--parasitics"]
        for key, value in fields.items():
            args.extend(["--" + key.replace("_", "-"), str(value)])
    assert main(["extract", *args, "--backend", "batch"]) == 1
    message = capsys.readouterr().err
    assert "--backend local" in message and "put the run in a request" not in message
    assert any(
        (key if request_document else "--" + key.replace("_", "-")) in message
        for key in fields
    )


def test_pex_bare_attach_follows_the_submitted_coefficient_path(
    tmp_path, resistor_layout, monkeypatch, capsys
):
    release = tmp_path / "release"
    (release / "models").mkdir(parents=True)
    (tmp_path / "current").symlink_to(release / "models", target_is_directory=True)
    tc = _tempco(release, {"poly": {"tc1_per_c": 0.001}})
    monkeypatch.chdir(tmp_path)
    _fake_leg_sim(monkeypatch, [])
    request = _async_inputs(tmp_path)
    flags = _cli_flags(Path("current/../tc.json"), 75)
    assert _cli_submit(tmp_path, resistor_layout, request, *flags) == 0
    capsys.readouterr()
    manifest = tmp_path / "art" / "pex-submit.json"
    monkeypatch.chdir(release)
    assert main(["pex", "--attach", str(manifest), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (
        report["extraction"]["resistance_temperature"]["coefficient_file"]["sha256"]
        == hashlib.sha256(tc.read_bytes()).hexdigest()
    )


@pytest.mark.parametrize("export", ["rail", "slice"])
def test_standalone_deck_identifies_its_temperature_before_hashing(tmp_path, export):
    tc = _tempco(tmp_path)
    output = tmp_path / "standalone.spice"
    options = {"resistance_temperature": ResistanceTemperature(str(tc), 75)}
    if export == "rail":
        report = extract_rail(rail_layout(tmp_path), [WEST, EAST], output, **options)
        block = report["resistance_subcircuit"]
    else:
        gds = _write_gds(_make_subcircuit_slice_layout(), tmp_path / "block.gds")
        report = run_extract(
            gds,
            "sky130",
            parasitics=True,
            subcircuit_cell="STAGE",
            subcircuit_output=str(output),
            **options,
        )
        block = report["subcircuit"]
    digest = hashlib.sha256(tc.read_bytes()).hexdigest()
    note = (
        "* parasitic resistance evaluated at 75 C (reference 25 C) "
        f"with tc.json (sha256 {digest})"
    )
    assert note in output.read_text().splitlines()
    assert block["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()


@pytest.mark.parametrize("mode,expected_exit", [([], 4), (["--dry-run"], 0)])
def test_pex_text_warns_once_about_held_roles(tmp_path, capsys, mode, expected_exit):
    flags = _cli_flags(_tempco(tmp_path), 75)
    code = main(
        [
            "pex",
            _gds(tmp_path),
            "--deck",
            "gf180mcu",
            "--extract-only",
            *mode,
            *flags,
            "-o",
            str(tmp_path / "out.spice"),
        ]
    )
    assert code == expected_exit
    lines = capsys.readouterr().out.splitlines()
    (warning,) = [s for s in lines if s.startswith("warning: resistance temperature:")]
    assert "cuts[0]" in warning


def test_graph_split_overflow_names_net_and_preserves_deck(tmp_path, capsys):
    gds = _write_gds(_strapped_layout(), tmp_path / "trunk.gds")
    tc = _tempco(tmp_path, {"poly_contact": {"tc1_per_c": 1e300}})
    out = tmp_path / "out.spice"
    out.write_text("previous valid deck\n")
    code = main(
        [
            "pex",
            gds,
            "--deck",
            "sky130",
            "--extract-only",
            "--resistance-graph",
            "--resistance-network",
            *_cli_flags(tc, 26),
            "-o",
            str(out),
            "--format",
            "json",
        ]
    )
    assert code == 1
    assert (
        "resistance graph overflows on net 'NT'"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert out.read_text() == "previous valid deck\n"

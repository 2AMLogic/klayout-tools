"""Regressions from the review of the ``sub_metals`` / ``gate_sidewalls``
keys (issue #11529): validator distinctions, resistance ports, the
coefficient-gap report, the PEX device-only leg and the neighbour query."""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
import re
import subprocess

import klayout.db as kdb
import pytest

from klayout_tools import extract_parasitics_cross, pex_netlist_text, pex_runset
from klayout_tools.cli import main
from klayout_tools.decks import (
    ExtractionDeck,
    ParasiticsDeck,
    get_extraction_deck,
)
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.parasitics_file import hash_checks, load_parasitics_file
from klayout_tools.parasitics_file_schema import ParasiticsFileError
from test_parasitics_file_sub_metals import (
    DIFF_CONTACT,
    GATE_CONTACT,
    RC,
    _document,
    _layout,
    _run,
)


def _li_level(layer="951/0", cut="950/0", name="li0"):
    return {
        "name": name,
        "layer": layer,
        **RC,
        "cuts": [{"name": "li0c", "layer": cut, "joins": "poly"}],
    }


@pytest.mark.parametrize(
    "name", ["diffusion", "metal0", "metal7", "0", "lower/local", "nfet_sd"]
)
def test_names_that_by_layer_already_uses_are_refused(tmp_path, name):
    doc = _document(sub_metals=[{**GATE_CONTACT, "name": name}])
    with pytest.raises(ExtractError, match="must not be the reserved role"):
        _run(tmp_path, doc)


def test_level_and_cut_names_cannot_collide_internally(tmp_path):
    """A level spelled like another level's cut registers separately."""
    doc = _document(
        sub_metals=[
            GATE_CONTACT,
            {**DIFF_CONTACT, "name": "gate_contact_cut_plicon"},
        ]
    )
    _, by_net = _run(tmp_path, doc)
    assert sorted(by_net) == ["D", "G", "S"]


@pytest.mark.parametrize(
    ("key", "roles"), [("role_a", [None, 0]), ("role_b", ["poly", None])]
)
def test_null_cross_layer_role_is_refused(tmp_path, key, roles):
    row = {"role_a": roles[0], "role_b": roles[1], "cap_ff_um": 0.1}
    doc = _document(cross_layer_sidewalls=[{**row, "lookback_um": 0.1}])
    with pytest.raises(ExtractError, match=re.escape(f"[0].{key} must be")):
        _run(tmp_path, doc)


@pytest.mark.parametrize(
    ("level", "where"),
    [
        (_li_level(layer="65/44"), "sub_metals[0].layer is 65/44"),
        (_li_level(layer="66/5"), "sub_metals[0].layer is 66/5"),
        (_li_level(cut="65/44"), "sub_metals[0].cuts[0].layer is 65/44"),
    ],
)
def test_layers_the_curated_deck_reads_are_refused(tmp_path, level, where):
    from helpers.parasitics_file_fixtures import sky130_document

    doc = sky130_document(sub_metals=[level])
    doc.pop("layers", None)
    with pytest.raises(ExtractError, match=re.escape(where)):
        _run(tmp_path, doc, deck="sky130")


def test_finfet_deck_refuses_sub_metals(tmp_path):
    from helpers.parasitics_file_fixtures import curated_document

    doc = curated_document("asap7", sub_metals=[_li_level(name="gate_contact")])
    for key in ("layers", "poly", "diffusion", "poly_contact"):
        doc.pop(key, None)
    doc["diffusion"] = doc["poly"] = doc["poly_contact"] = None
    doc["diffusion_contacts"] = None
    path = tmp_path / "a.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ParasiticsFileError, match="'sub_metals' cannot be applied"):
        load_parasitics_file(str(path), deck=get_extraction_deck("asap7"))


def test_new_deck_fields_are_keyword_only():
    """Existing positional constructor calls keep their meaning."""
    for cls, names in (
        (ParasiticsDeck, {"gate_sidewalls", "sub_metals"}),
        (ExtractionDeck, {"sub_metals"}),
    ):
        fields = {f.name for f in dataclasses.fields(cls) if f.name in names}
        assert fields == names
        parameters = inspect.signature(cls).parameters
        for name in names:
            assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY


def test_level_resistance_is_measured_between_its_cuts(tmp_path):
    """A 10 x 1 um strip with cut rows along its two long edges is 0.1
    squares across (about 1 ohm at 10 ohm/sq), not 10 along it."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def box(layer, x1, y1, x2, y2):
        top.shapes(layout.layer(layer, 0)).insert(kdb.DBox(x1, y1, x2, y2))

    box(110, 0, 0, 10, 1)
    for x in (0.0, 4.9, 9.8):
        box(111, x, 0, x + 0.2, 0.1)
        box(112, x, 0.9, x + 0.2, 1.0)
    box(100, 0, -0.5, 10, 0.1)
    box(102, 0, 0.9, 10, 1.5)
    top.shapes(layout.layer(102, 10)).insert(kdb.DText("A", kdb.DTrans(5.0, 1.2)))
    layout.write(str(tmp_path / "r.gds"))
    path = tmp_path / "r.json"
    path.write_text(json.dumps(_document(sub_metals=[GATE_CONTACT])))
    report = run_extract(
        str(tmp_path / "r.gds"),
        None,
        output=str(tmp_path / "r.spice"),
        parasitics=True,
        parasitics_file=str(path),
        parasitics_top_cell_only=True,
    )
    (net,) = report["parasitics"]["nets"]
    level = next(b for b in net["by_layer"] if b["layer"] == "gate_contact")
    assert level["resistance_ohm"] < 2.0
    assert net["resistance_ohm_top_cell"] == pytest.approx(net["resistance_ohm"])


def test_gap_report_lists_sub_metal_pairs_until_curated(tmp_path):
    pair = {"gate_contact", "diff_contact"}

    def listed(doc):
        report, _ = _run(tmp_path, doc, critical_net_all=True)
        gaps = report["parasitics"]["cross_layer_pairs_without_coefficient"]
        return any({g["role_a"], g["role_b"]} == pair for g in gaps)

    assert listed(_document())
    row = {
        "role_a": "gate_contact",
        "role_b": "diff_contact",
        "cap_ff_um": 0.5,
        "lookback_um": 0.05,
    }
    assert not listed(_document(cross_layer_sidewalls=[row]))


def _floating_gate_fixture(tmp_path):
    """A sky130 NMOS whose floating gate only a ``sub_metals`` level joins to
    the ``G`` pad: writes the layout and the coefficient file."""
    from helpers.parasitics_file_fixtures import sky130_document

    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def box(layer, datatype, x1, y1, x2, y2):
        shapes = top.shapes(layout.layer(layer, datatype))
        shapes.insert(kdb.DBox(x1, y1, x2, y2))

    box(65, 20, -0.5, 0, 0.6, 0.5)  # diff
    box(93, 44, -0.6, -0.1, 0.7, 0.6)  # nsdm
    box(66, 20, 0, -0.2, 0.15, 1.2)  # poly
    box(950, 0, 0.0, 1.0, 0.15, 1.15)
    box(951, 0, 0.0, 0.9, 0.6, 1.3)
    box(952, 0, 0.3, 1.0, 0.45, 1.15)
    box(67, 20, 0.25, 0.9, 1.0, 1.3)  # li1 pad
    top.shapes(layout.layer(67, 5)).insert(kdb.DText("G", kdb.DTrans(0.8, 1.1)))
    layout.write(str(tmp_path / "g.gds"))
    level = _li_level()
    level["cuts"].append({"name": "up", "layer": "952/0", "joins": 0})
    doc = sky130_document(sub_metals=[level])
    doc.pop("layers", None)
    path = tmp_path / "g.json"
    path.write_text(json.dumps(doc))
    return doc, path


def test_device_only_leg_keeps_sub_metal_connectivity(tmp_path):
    """Beside ``--deck`` the file joins the floating sky130 gate to a pad;
    both PEX legs must see that net."""
    doc, path = _floating_gate_fixture(tmp_path)

    options = pex_runset.PexExtractOptions(
        **{
            f.name: None
            for f in dataclasses.fields(pex_runset.PexExtractOptions)
            if f.default is dataclasses.MISSING
            and f.default_factory is dataclasses.MISSING
        }
    )
    options = dataclasses.replace(options, parasitics_file=str(path))
    kwargs = options.device_only_kwargs("sky130")
    assert kwargs["parasitics_file"] == str(path)
    reports = {}
    for leg, parasitics in (("full", True), ("device", False)):
        reports[leg] = run_extract(
            str(tmp_path / "g.gds"),
            "sky130",
            output=str(tmp_path / f"{leg}.spice"),
            parasitics=parasitics,
            parasitics_file=str(path),
        )
    nets = {
        leg: [d["nets"] for d in report["devices"]] for leg, report in reports.items()
    }
    assert nets["full"] == nets["device"]
    assert "G" in nets["device"][0].values()
    parity = pex_netlist_text._device_only_parity(
        str(tmp_path / "full.spice"), str(tmp_path / "device.spice")
    )
    assert parity["device_cards_match"] is True
    # The parasitic-free report still pins the file that wired it.
    record = reports["device"]["provenance"]["deck"]["coefficient_file"]
    assert record["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text(json.dumps(doc) + " ")
    _, row = hash_checks(reports["device"], report_path=str(tmp_path / "r.json"))
    assert row is not None and row["match"] is False


@pytest.mark.parametrize("as_request", [False, True])
def test_cli_takes_a_sub_metals_file_without_parasitics(tmp_path, capsys, as_request):
    """The verb itself, not only ``run_extract``, and ``--check --rerun``
    replays the file it names."""
    # Inside a checkout, so the report records repo-relative paths to replay.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _, path = _floating_gate_fixture(tmp_path)
    gds, spice = str(tmp_path / "g.gds"), str(tmp_path / "s.spice")
    if as_request:
        request = tmp_path / "request.json"
        fields = {"file": gds, "deck": "sky130", "parasitics_file": str(path)}
        request.write_text(json.dumps({**fields, "output": spice}))
        argv = [str(request)]
    else:
        argv = [gds, "--deck", "sky130", "--parasitics-file", str(path), "-o", spice]
    assert main(["extract", *argv, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["parasitics"] is None
    assert "G" in report["devices"][0]["nets"].values()
    record = report["provenance"]["deck"]["coefficient_file"]
    assert record["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()

    committed = tmp_path / "r.json"
    committed.write_text(json.dumps(report))
    check = ["extract", "--check", str(committed), "--format", "json"]
    for extra in ([], ["--rerun"]):
        code = main([*check, *extra])
        result = json.loads(capsys.readouterr().out)
        assert code == 0, result
    path.write_text(path.read_text() + " ")
    assert main([*check, "--rerun"]) == 3


def test_cli_still_needs_parasitics_for_a_coefficient_only_file(tmp_path, capsys):
    path = tmp_path / "c.json"
    path.write_text("{}")
    argv = ["extract", "x.gds", "--deck", "sky130", "--parasitics-file", str(path)]
    assert main([*argv, "--format", "json"]) == 2
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message == "--parasitics-file requires --parasitics"


def test_device_only_leg_skips_a_coefficient_only_file(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{}")
    source = pex_runset.layer_source_file
    assert source("sky130", str(path)) is None
    assert source("sky130", str(tmp_path / "missing.json")) is None
    assert source(None, str(path)) == str(path)


def test_gate_pass_only_measures_nearby_nets(tmp_path, monkeypatch):
    """Distant nets add no facing-length measurements."""
    calls = []
    measure = extract_parasitics_cross._gate_facing_length_um

    def counting(*args):
        calls.append(args)
        return measure(*args)

    monkeypatch.setattr(extract_parasitics_cross, "_gate_facing_length_um", counting)
    layout = _layout()
    top = layout.top_cell()
    for i in range(20):
        x = 5.0 + i
        top.shapes(layout.layer(120, 0)).insert(kdb.DBox(x, 0, x + 0.1, 0.5))
        top.shapes(layout.layer(102, 0)).insert(kdb.DBox(x, 0, x + 0.1, 0.5))
        top.shapes(layout.layer(122, 0)).insert(kdb.DBox(x, 0.1, x + 0.05, 0.2))
        text = kdb.DText(f"far{i}", kdb.DTrans(x + 0.05, 0.3))
        top.shapes(layout.layer(102, 10)).insert(text)
    layout.write(str(tmp_path / "f.gds"))
    row = {"role": "diff_contact", "cap_ff_um": 0.2, "lookback_um": 0.05}
    path = tmp_path / "f.json"
    path.write_text(json.dumps(_document(gate_sidewalls=[row])))
    report = run_extract(
        str(tmp_path / "f.gds"),
        None,
        output=str(tmp_path / "f.spice"),
        parasitics=True,
        parasitics_file=str(path),
    )
    assert len(report["parasitics"]["nets"]) == 23
    assert len(calls) == 1  # S is within the lookback; D and far nets are not

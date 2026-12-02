"""Substrate body pins of abstracted standard cells are checked by ``klt lvs``
from a flat NMOS bulk-net analysis (issue #8325).

A ``--abstract-cell-lef`` pin drawn on a substrate layer (sky130 ``VNB``,
gf180mcu ``VPW``) binds to the deck's synthesized substrate global in
abstract-cell extraction, so the abstract netlist cannot tell a tied
substrate from an untied one (issue #4363 kept it disclosed). When
``power_connectivity.expected_nets`` names such a pin and the layout is a GDS
``klt lvs`` extracts itself, a second, flat extraction of the same GDS reads
every NMOS device's bulk net: the labelled ground rail when the taps tie it,
``vsubs`` when no tap survives, the wrong rail when miswired. The answer is
folded in at pin-name level and named by ``substrate_pin_method``; without
that evidence the pin stays in ``excluded_pins`` with a reason.

The synthetic controls use the corpus ``sky130_fd_sc_hd__inv_1`` (always
present) with parent-level substrate taps; the foundry ``inv_1`` + tap-cell
controls live in ``test_abstract_substrate_body_pins_foundry.py`` and need
the ciel-installed PDKs (they skip without them).
"""

import json
from pathlib import Path

import jsonschema
import klayout.db as kdb

import klayout_tools.extract as extract_module
from klayout_tools.extract import ExtractError
from klayout_tools.lvs_substrate import (
    FlatNmosBulk,
    NmosBody,
    nmos_bodies,
    substrate_pin_findings,
)
from test_abstract_nwell_body_pins import (
    _SKY130_LEF_PINS,
    _SYN_CELL,
    _SYN_LEF_PIN,
    _SYN_PINS,
    _extract,
    _lef,
    _lvs,
    _synthetic_row,
)

CORPUS = Path(__file__).parent / "corpus"
_RESPONSE_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)
#: The published ``power_connectivity`` sub-schema alone, with the response's
#: ``$defs`` beside it so its ``power_finding`` reference resolves.
_POWER_SCHEMA = {
    "$defs": _RESPONSE_SCHEMA["$defs"],
    "$ref": "#/$defs/power_connectivity",
}
_METHOD = {"method": "flat-device-bulk", "pins": ["VNB"]}


# --- Synthetic sky130-deck rows from the corpus inverter ----------------------


def _corpus_row(tie, *, taps=1):
    """Two abutted corpus ``sky130_fd_sc_hd__inv_1`` cells beside ``taps``
    parent-level substrate taps: ``tie`` is ``"VGND"`` (a tap to the ground
    rail), ``"VPWR"`` (the wrong rail) or ``None`` (no tap at all). With
    ``taps=2`` the second tap is drawn without its via up to the rail -- one
    of a redundant pair cut."""
    layout = kdb.Layout()
    layout.read(str(CORPUS / "sky130" / "sky130_fd_sc_hd__inv_1.gds"))
    cell = layout.top_cell()
    top = layout.create_cell("top")
    pitch = kdb.Region(cell.shapes(layout.layer(236, 0))).bbox().width()
    for index in range(2):
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(index * pitch, 0)))
        for pin, x, y in [("a", 445, 1190), ("y", 905, 1190)]:
            top.shapes(layout.layer(67, 5)).insert(
                kdb.Text(f"{pin}{index}", kdb.Trans(index * pitch + x, y))
            )
    label = layout.layer(68, 5)
    top.shapes(label).insert(kdb.Text("VPWR", kdb.Trans(pitch, 2720)))
    top.shapes(label).insert(kdb.Text("VGND", kdb.Trans(pitch, 0)))
    for index in range(taps):
        # A substrate tap beside the row: `tap` outside every nwell and its
        # licon; with a tie, the li1/mcon/met1 path up to the rail it names.
        x = (2 + index) * 1400
        shapes = [
            ((65, 44), (x + 40, 900, x + 160, 1020)),
            ((66, 44), (x + 70, 930, x + 130, 990)),
        ]
        if tie is not None and not (taps == 2 and index == 1):
            if tie == "VGND":
                shapes += [
                    ((67, 20), (x + 40, 0, x + 160, 1020)),
                    ((67, 44), (x + 70, -85, x + 130, 85)),
                    ((68, 20), (x - 300, -240, x + 400, 240)),
                ]
            else:
                shapes += [
                    ((67, 20), (x + 40, 900, x + 160, 2800)),
                    ((67, 44), (x + 70, 2635, x + 130, 2805)),
                    ((68, 20), (x - 300, 2635, x + 400, 2805)),
                ]
        for (layer, datatype), box in shapes:
            top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(*box))
    return layout


def _write(tmp_path, layout, name="row.gds"):
    path = tmp_path / name
    layout.write(str(path))
    return str(path)


def _inline(tmp_path, gds, lef, expected, *, cells=(_SYN_CELL,), cell=None, pins=None):
    """`klt lvs` extracting ``gds`` itself, abstracting ``cells`` by ``lef``,
    against a gate-level reference of two ``cell`` instances."""
    return _lvs(
        tmp_path,
        None,
        lef,
        cell or _SYN_CELL,
        pins or _SYN_PINS,
        ("A", "Y"),
        2,
        expected,
        layout={
            "file": gds,
            "deck": "sky130",
            "top": "top",
            "abstract_cells": list(cells),
            "abstract_cell_lef": [lef],
        },
    )


#: Corpus ``sky130_fd_sc_hd__inv_1`` with the real LEF's well ports beside the
#: metal/li1 pins its own labels resolve.
_INV_CELL = "sky130_fd_sc_hd__inv_1"
_INV_LEF = _lef(
    _INV_CELL,
    _SKY130_LEF_PINS
    + [
        ("A", "SIGNAL", "li1", [(0.14, 0.9, 0.3, 1.1)]),
        ("Y", "SIGNAL", "li1", [(0.9, 0.9, 1.1, 1.1)]),
        ("VPWR", "POWER", "met1", [(0.0, 2.48, 1.38, 2.96)]),
        ("VGND", "GROUND", "met1", [(0.0, -0.24, 1.38, 0.24)]),
    ],
)
_INV_PINS = {
    "A": "SIGNAL",
    "Y": "SIGNAL",
    "VGND": "GROUND",
    "VNB": "GROUND",
    "VPB": "POWER",
    "VPWR": "POWER",
}
#: The corpus row draws no well tap, so its floating well is left to the
#: consistency check (`VPB` still counts as checked by the n-well method).
_EXPECTED = {"VPWR": "VPWR", "VGND": "VGND", "VNB": "VGND"}


def _corpus_power(tmp_path, tie, expected=_EXPECTED, *, taps=1, name="row"):
    lef = tmp_path / f"{name}.lef"
    lef.write_text(_INV_LEF)
    return _inline(
        tmp_path,
        _write(tmp_path, _corpus_row(tie, taps=taps), f"{name}.gds"),
        str(lef),
        expected,
        cells=(_INV_CELL,),
        cell=_INV_CELL,
        pins=_INV_PINS,
    )


def _substrate_finding(power, pin="VNB"):
    (finding,) = [f for f in power["findings"] if f["pin"] == pin]
    return finding


def test_tied_substrate_pin_is_answered_from_the_flat_bulk_nets(tmp_path):
    """AC: with ``expected_nets`` naming ``VNB`` on an abstracted block whose
    substrate is physically tied, the expectation runs -- absent from
    ``unchecked_expected_pins`` and ``excluded_pins``, ``status: match`` --
    and ``well_pin_method`` is unchanged."""
    power = _corpus_power(tmp_path, "VGND")
    assert power["status"] == "match", power["findings"]
    assert power["unchecked_expected_pins"] == []
    assert power["excluded_pins"] == []
    assert "VNB" in power["power_pins"]
    assert power["substrate_pin_method"] == _METHOD
    assert power["well_pin_method"] == {
        "method": "abstract-well-conductor",
        "pins": ["VPB"],
    }
    assert power["findings"] == []
    # The additive field, populated, validates against the published schema.
    jsonschema.validate(power, _POWER_SCHEMA, cls=jsonschema.Draft202012Validator)
    assert (
        "substrate_pin_method"
        in _RESPONSE_SCHEMA["$defs"]["power_connectivity"]["properties"]
    )


def test_untied_substrate_is_a_mismatch_naming_vsubs(tmp_path):
    """Fault control: no substrate tap at all -- every NMOS body falls back to
    the deck's synthesized global, and the finding names the pin and it."""
    power = _corpus_power(tmp_path, None)
    assert power["status"] == "mismatch"
    assert power["substrate_pin_method"] == _METHOD
    assert power["unchecked_expected_pins"] == []
    assert power["excluded_pins"] == []
    finding = _substrate_finding(power)
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["severity"] == "error"
    assert finding["expected_net"] == "VGND"
    assert [(g["net"], g["instance_count"]) for g in finding["nets"]] == [("vsubs", 2)]
    assert finding["instance_count"] == 2
    assert "synthesized substrate global" in finding["description"]


def test_wrong_rail_substrate_is_a_mismatch_naming_the_net_reached(tmp_path):
    """Fault control: the tap wired to the positive rail names that rail."""
    power = _corpus_power(tmp_path, "VPWR")
    assert power["status"] == "mismatch"
    finding = _substrate_finding(power)
    assert [g["net"] for g in finding["nets"]] == ["VPWR"]
    assert "reached when no drawn substrate tap" not in finding["description"]


def test_cut_one_of_two_taps_still_matches(tmp_path):
    """AC: a redundant tie -- one of two good taps cut -- is still ``match``
    (the flat bulk net stays on ground); the test pins it so a future per-tap
    check cannot flip it silently."""
    power = _corpus_power(tmp_path, "VGND", taps=2)
    assert power["status"] == "match", power["findings"]
    assert power["substrate_pin_method"] == _METHOD


# --- Indeterminate paths keep the #4363 disclosure, with a reason ------------


def test_preextracted_netlist_keeps_the_pin_excluded_with_a_reason(tmp_path):
    """A pre-extracted ``layout.netlist`` carries no GDS to analyse: the pin
    stays in ``excluded_pins`` and ``unchecked_expected_pins``, the method is
    ``null``, and the reason says why rather than passing or failing it."""
    report, lef = _extract(
        tmp_path, _corpus_row("VGND"), "sky130", _INV_CELL, _INV_LEF, tag="two"
    )
    power = _lvs(tmp_path, report, lef, _INV_CELL, _INV_PINS, ("A", "Y"), 2, _EXPECTED)
    assert power["status"] == "match", power["findings"]
    assert power["substrate_pin_method"] is None
    assert power["unchecked_expected_pins"] == ["VNB"]
    (excluded,) = power["excluded_pins"]
    assert excluded["pin"] == "VNB"
    assert "pre-extracted layout.netlist" in excluded["reason"]
    assert "layout.file" in excluded["reason"]
    # A changed declaration alone cannot turn it into a match.
    assert "VNB" not in power["power_pins"]


def test_flat_extraction_failure_is_indeterminate(tmp_path, monkeypatch):
    """A failed flat extraction never becomes a verdict: the pin is excluded
    with the failure, the metal pins are still checked, the method is null."""

    def _boom(*_args, **_kwargs):
        raise ExtractError("no top cell found")

    monkeypatch.setattr(extract_module, "extract_netlist_from_layout", _boom)
    power = _corpus_power(tmp_path, "VGND")
    assert power["status"] == "match"
    assert power["substrate_pin_method"] is None
    assert power["unchecked_expected_pins"] == ["VNB"]
    (excluded,) = power["excluded_pins"]
    assert "flat extraction that reads the NMOS bulk nets failed" in excluded["reason"]
    assert "no top cell found" in excluded["reason"]


def test_layout_without_nmos_is_indeterminate(tmp_path):
    """A PMOS-only synthetic cell: no bulk net evidences the tie, so the pin
    is excluded with that reason rather than matched on no evidence."""
    lef = tmp_path / "pwell.lef"
    lef.write_text(
        _lef(
            _SYN_CELL,
            [_SYN_LEF_PIN, ("VNB", "GROUND", "pwell", [(0.5, 0.0, 1.5, 1.0)])],
        )
    )
    power = _inline(
        tmp_path,
        _write(tmp_path, _synthetic_row(), "pmos.gds"),
        str(lef),
        {"VPB": "VPWR", "VPWR": "VPWR", "VNB": "VGND"},
        pins={**_SYN_PINS, "VNB": "GROUND"},
    )
    assert power["status"] == "match"
    assert power["substrate_pin_method"] is None
    (excluded,) = power["excluded_pins"]
    assert excluded["pin"] == "VNB"
    assert "no NMOS device" in excluded["reason"]
    assert "VNB" in power["unchecked_expected_pins"]


def test_flat_extraction_runs_only_when_a_substrate_pin_is_expected(
    tmp_path, monkeypatch
):
    """AC: no flat extraction for a run whose ``expected_nets`` names no
    substrate-layer pin (the #4363 disclosure stands, method null); exactly
    one otherwise."""
    real = extract_module.extract_netlist_from_layout
    calls = []
    monkeypatch.setattr(
        extract_module,
        "extract_netlist_from_layout",
        lambda *args, **kwargs: calls.append(1) or real(*args, **kwargs),
    )
    power = _corpus_power(tmp_path, "VGND", {"VPWR": "VPWR", "VGND": "VGND"})
    assert calls == []
    assert power["substrate_pin_method"] is None
    (excluded,) = power["excluded_pins"]
    assert excluded["pin"] == "VNB"
    assert "well/substrate-layer LEF pin; its per-instance net" in excluded["reason"]
    power = _corpus_power(tmp_path, "VGND", _EXPECTED, name="row2")
    assert len(calls) == 1
    assert power["substrate_pin_method"] == _METHOD


def test_text_report_prints_the_substrate_method(capsys):
    from klayout_tools.cli.lvs_cmd import _print_excluded_pins

    _print_excluded_pins({**_corpus_block(), "substrate_pin_method": _METHOD})
    assert "substrate_pin_method: flat-device-bulk (VNB)" in capsys.readouterr().out
    _print_excluded_pins(_corpus_block())
    assert "substrate_pin_method" not in capsys.readouterr().out


def _corpus_block():
    return {"excluded_pins": [], "well_pin_method": None}


# --- The finding itself -------------------------------------------------------


def _bodies(**counts):
    return [NmosBody(net) for net, count in counts.items() for _ in range(count)]


def test_finding_counts_devices_and_names_the_offending_net_only():
    """Unit: one finding per pin, grouping the offending bulk nets with their
    NMOS counts and no instance sample (no placement mapping is reported --
    issue #8325's rejected per-instance attribution). A DNWELL island left
    open reads ``vsubs_iso<n>``; the report names that net, never an
    instance."""
    devices = _bodies(A_GND=1, vsubs_iso1=1)
    (finding,) = substrate_pin_findings("VNB", "A_GND", devices, "vsubs")
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["severity"] == "error"
    assert finding["pin"] == "VNB"
    assert finding["expected_net"] == "A_GND"
    assert finding["instance_count"] == 2
    (group,) = finding["nets"]
    assert group == {
        "net": "vsubs_iso1",
        "instance_count": 1,
        "instances": [],
        "instances_truncated": True,
    }
    assert "reached when no drawn substrate tap" in finding["description"]
    # Only the offending net is named as reached.
    assert "'vsubs_iso1' (1 NMOS device(s))" in finding["description"]
    assert "'A_GND' (1 NMOS" not in finding["description"]
    assert substrate_pin_findings("VNB", "VGND", _bodies(VGND=3), "vsubs") == []
    # Case folds like the abstract path; a body on no net is offending.
    (finding,) = substrate_pin_findings(
        "VNB", "VGND", [NmosBody("vgnd"), NmosBody(None)], "vsubs"
    )
    assert [g["net"] for g in finding["nets"]] == [None]


def _spice_bodies(tmp_path):
    spice = tmp_path / "bodies.spice"
    spice.write_text(
        "M1 d1 g1 s1 VGND nfet w=1 l=0.15\n"
        "M2 d2 g2 s2 VGND nfet w=1 l=0.15\n"
        "M3 d3 g3 s3 vsubs nfet w=1 l=0.15\n"
        "M4 d4 g4 s4 vdd pfet w=1 l=0.15\n"
    )
    netlist = kdb.Netlist()
    netlist.read(str(spice), kdb.NetlistSpiceReader())
    return netlist


def test_nmos_bodies_reads_the_body_terminal(tmp_path):
    """Unit: the census lists the ``B`` terminal of each device of the given
    class only (the SPICE reader upper-cases names; the extraction's own
    netlists carry the deck's ``nfet`` spelling)."""
    netlist = _spice_bodies(tmp_path)

    def nets(cls):
        return sorted(body.net for body in nmos_bodies(netlist, cls))

    assert nets("NFET") == ["VGND", "VGND", "VSUBS"]
    assert nets("PFET") == ["VDD"]
    assert nets("RES") == []


def _excluded_block(status="match", instance_count=3):
    """A finished block as `_power_connectivity_report` leaves it for a row
    whose only substrate-layer pin, ``VNB``, was set aside (issue #4363)."""
    return {
        "status": status,
        "reason": None if status != "unchecked" else "nothing else to check",
        "power_pins": ["VGND", "VPWR"] if status != "unchecked" else [],
        "instance_count": instance_count,
        "unchecked_expected_pins": ["VNB"],
        "excluded_pins": [
            {
                "pin": "VNB",
                "cells": ["X__INV_1"],
                "instance_count": 3,
                "reason": "well/substrate-layer LEF pin; ...",
            }
        ],
        "findings": [],
        "finding_count": 0,
    }


_SUBSTRATE = frozenset({("X__INV_1", "VNB")})


def _in_cell(net, count, cell="X__INV_1"):
    """``count`` NMOS bodies on ``net``, drawn inside the ``cell`` placement."""
    return tuple(NmosBody(net, (cell,)) for _ in range(count))


def test_apply_substrate_pins_folds_the_flat_answer_into_the_block():
    """Unit: the block post-processor. Not expected -- untouched, thunk never
    called; answered -- disclosed nowhere, checked everywhere; indeterminate --
    disclosed with the cause; a block with nothing else to check gets a real
    verdict and the instances its body pins were on."""
    from klayout_tools.lvs_substrate import apply_substrate_pins

    calls = []

    def census():
        calls.append(1)
        return FlatNmosBulk(devices=_in_cell("VGND", 3))

    block = _excluded_block()
    out = apply_substrate_pins(block, {"VNB": "VGND"}, frozenset(), census)
    assert out is block and calls == []
    assert block["substrate_pin_method"] is None
    assert [e["pin"] for e in block["excluded_pins"]] == ["VNB"]

    block = apply_substrate_pins(_excluded_block(), {"VNB": "VGND"}, _SUBSTRATE, census)
    assert calls == [1]
    assert block["status"] == "match"
    assert block["power_pins"] == ["VGND", "VNB", "VPWR"]
    assert block["excluded_pins"] == []
    assert block["unchecked_expected_pins"] == []
    assert block["instance_count"] == 3
    assert block["substrate_pin_method"] == _METHOD

    untied = apply_substrate_pins(
        _excluded_block(),
        {"VNB": "VGND"},
        _SUBSTRATE,
        lambda: FlatNmosBulk(devices=_in_cell("vsubs", 3)),
    )
    assert untied["status"] == "mismatch"
    assert untied["finding_count"] == 1
    assert untied["substrate_pin_method"] == _METHOD

    indeterminate = apply_substrate_pins(
        _excluded_block(),
        {"VNB": "VGND"},
        _SUBSTRATE,
        lambda: FlatNmosBulk(reason="no GDS to analyse"),
    )
    assert indeterminate["status"] == "match"
    assert indeterminate["substrate_pin_method"] is None
    assert indeterminate["power_pins"] == ["VGND", "VPWR"]
    assert indeterminate["unchecked_expected_pins"] == ["VNB"]
    (excluded,) = indeterminate["excluded_pins"]
    assert excluded["reason"] == "no GDS to analyse"

    bare = apply_substrate_pins(
        _excluded_block("unchecked", 0), {"VNB": "VGND"}, _SUBSTRATE, census
    )
    assert bare["status"] == "match"
    assert bare["reason"] is None
    assert bare["power_pins"] == ["VNB"]
    assert bare["instance_count"] == 3

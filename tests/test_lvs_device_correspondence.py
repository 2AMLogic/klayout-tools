"""``device_correspondence[]`` on the ``klt lvs`` report (issue #10568).

One row per device pair the comparer matched, each side naming the input
devices the compared one stands for: the SPICE cards of a netlist, the ``klt
extract`` devices of a layout. These tests look a schematic instance up and
find its layout devices, through folds, flattens and the ``subckt-call``
conversion, and check what a report says when it does not know.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools import lvs_combine_lineage
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.lvs_device_identity import (
    device_members,
    forget_members,
    stamp_read_devices,
)
from klayout_tools.lvs_fold_members import combine_circuit_devices
from klayout_tools.lvs_mos_options import split_layout_mos_flavours
from klayout_tools.pdk_models import MOS_FLAVOUR_PROPERTY

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)

#: ``tests/test_lvs.py``'s ``_MULTIFINGER_LAYOUT_SPICE`` and the reference of
#: ``test_subckt_call_m_expansion_matches_multifinger_layout``.
_MULTIFINGER_LAYOUT = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.325U L=0.15U
M1B Y A VGND VGND nfet W=0.325U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""
_MULTIPLIER_REFERENCE = """
.subckt inv A Y VPWR VGND
XM1 Y A VGND VGND sky130_fd_pr__nfet_01v8 L=0.15u W=0.325u nf=1 mult=2 m=2
XM2 Y A VPWR VPWR sky130_fd_pr__pfet_01v8 L=0.15u W=1.0u
.ends
"""
#: Two leaves, each with an ``M1`` and an ``R1``; ``leafa`` draws its ``M1`` as
#: two fingers and its resistor as a series string.
_LEAVES_LAYOUT = """
.subckt leafa d g s b
M1 d g s b nfet W=5u L=0.15u
M1B d g s b nfet W=5u L=0.15u
R1 d n1 1k
R2 n1 n2 1k
R3 n2 s 1k
.ends
.subckt leafb d g s b
M1 d g s b nfet W=2u L=0.15u
.ends
.subckt top a y vgnd
X1 a y vgnd vgnd leafa
X2 y a vgnd vgnd leafa
X3 a a vgnd vgnd leafb
.ends
"""
_LEAVES_REFERENCE = """
.subckt leafa d g s b
M1 d g s b nfet W=10u L=0.15u
R1 d s 3k
.ends
.subckt leafb d g s b
M1 d g s b nfet W=2u L=0.15u
.ends
.subckt top a y vgnd
X1 a y vgnd vgnd leafa
X2 y a vgnd vgnd leafa
X3 a a vgnd vgnd leafb
.ends
"""


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """``tmp_path`` as a repo root, so ``--check --rerun`` can locate inputs."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _run(
    root: Path,
    layout: str,
    reference: str,
    options: dict[str, Any] | None = None,
    *,
    top: str = "top",
    layout_extra: dict[str, Any] | None = None,
    reference_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    (root / "layout.spice").write_text(layout)
    (root / "ref.spice").write_text(reference)
    return run_lvs(
        json.dumps(
            {
                "layout": {
                    "netlist": str(root / "layout.spice"),
                    "top": top,
                    **(layout_extra or {}),
                },
                "reference": {
                    "netlist": str(root / "ref.spice"),
                    "top": top,
                    **(reference_extra or {}),
                },
                "options": options or {},
            }
        )
    )


def _multifinger(root: Path, **options: Any) -> dict[str, Any]:
    return _run(
        root,
        _MULTIFINGER_LAYOUT,
        _MULTIPLIER_REFERENCE,
        options,
        top="inv",
        reference_extra={"form": "subckt-call"},
    )


def _rows_of(report: dict[str, Any], circuit: str, instance: str) -> list[dict]:
    """How a caller looks a schematic instance up: by subckt and card name."""
    return [
        row
        for row in report["device_correspondence"]
        if any(
            (member["source"]["circuit"], member["source"]["instance"])
            == (circuit, instance)
            for member in row["reference"]["members"] or ()
        )
    ]


def _instances(side: dict[str, Any]) -> list[str | None]:
    return [member["source"]["instance"] for member in side["members"]]


def _names(side: dict[str, Any]) -> list[str]:
    return [member["name"] for member in side["members"]]


# --------------------------------------------------------------------------- #
# Netlist inputs: folds, the m= expansion, leaf circuits, flattening
# --------------------------------------------------------------------------- #


def test_a_folded_group_names_both_fingers_and_both_expanded_cards(tmp_path):
    report = _multifinger(tmp_path, combine_devices=True)

    assert report["status"] == "match"
    assert len(report["device_correspondence"]) == 2
    (row,) = _rows_of(report, "INV", "XM1")
    assert row == {
        "reference": {
            "circuit": "INV",
            "class": "NFET",
            "name": "1_M0",
            "members": [
                {
                    "name": name,
                    "class": "NFET",
                    "source": {"circuit": "INV", "device": name, "instance": "XM1"},
                    "placement": None,
                }
                for name in ("1_M0", "1_M1")
            ],
        },
        "layout": {
            "circuit": "INV",
            "class": "NFET",
            "name": "1",
            "members": [
                {
                    "name": name,
                    "class": "NFET",
                    "source": {
                        "circuit": "INV",
                        "device": name,
                        "instance": f"M{name}",
                    },
                    "placement": None,
                }
                for name in ("1", "1B")
            ],
        },
    }
    (other,) = _rows_of(report, "INV", "XM2")
    assert _instances(other["reference"]) == ["XM2"]
    assert _instances(other["layout"]) == ["M2"]
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_without_combining_every_pair_has_one_member_on_each_side(tmp_path):
    report = _multifinger(tmp_path)

    rows = report["device_correspondence"]
    assert report["status"] == "match"
    assert len(rows) == report["counts"]["devices"]["matched"] == 3
    assert all(len(row[side]["members"]) == 1 for row in rows for side in row)
    # Each m= copy is its own reference device here, and both resolve to XM1.
    pairs = _rows_of(report, "INV", "XM1")
    assert sorted(_instances(row["layout"])[0] for row in pairs) == ["M1", "M1B"]


def test_same_named_devices_of_two_leaves_and_two_classes_stay_apart(tmp_path):
    report = _run(
        tmp_path, _LEAVES_LAYOUT, _LEAVES_REFERENCE, {"combine_devices": True}
    )

    assert report["status"] == "match"
    assert len(report["device_correspondence"]) == 3
    found = {
        (circuit, card): _instances(_rows_of(report, circuit, card)[0]["layout"])
        for circuit, card in (("LEAFA", "M1"), ("LEAFA", "R1"), ("LEAFB", "M1"))
    }
    assert found == {
        ("LEAFA", "M1"): ["M1", "M1B"],
        ("LEAFA", "R1"): ["R1", "R2", "R3"],
        ("LEAFB", "M1"): ["M1"],
    }


@pytest.mark.parametrize(
    "combine",
    [{"combine_devices": True}, {"combine_devices_per_circuit": {"LEAFA": True}}],
    ids=["whole-netlist", "per-circuit"],
)
def test_a_flattened_instance_keeps_its_leaf_card_and_its_own_name(tmp_path, combine):
    """Each flattened copy of ``leafa`` is a row of its own: ``source`` names
    the card they share, ``name`` the copy. The per-circuit fold runs before
    the flatten, the whole-netlist one after it; both read the same."""
    report = _run(
        tmp_path,
        _LEAVES_LAYOUT,
        _LEAVES_REFERENCE,
        {**combine, "flatten_layout": True, "flatten_reference": True},
    )

    assert report["status"] == "match"
    rows = _rows_of(report, "LEAFA", "M1")
    assert [row["reference"]["name"] for row in rows] == ["1.1", "2.1"]
    assert {row["layout"]["circuit"] for row in rows} == {"TOP"}
    assert [_names(row["layout"]) for row in rows] == [
        ["1.1", "1.1B"],
        ["2.1", "2.1B"],
    ]
    assert [_instances(row["layout"]) for row in rows] == [["M1", "M1B"]] * 2


def test_a_per_circuit_fold_that_fails_leaves_the_membership_unknown(
    tmp_path, monkeypatch
):
    def _fail(self: kdb.Circuit) -> None:
        raise RuntimeError("Internal error in Circuit.combine_devices")

    monkeypatch.setattr(kdb.Circuit, "combine_devices", _fail)
    report = _run(
        tmp_path,
        _LEAVES_REFERENCE,
        _LEAVES_REFERENCE,
        {"combine_devices_per_circuit": {"LEAFA": True}},
    )

    members = {
        (row["layout"]["circuit"], row["layout"]["class"]): row["layout"]["members"]
        for row in report["device_correspondence"]
    }
    assert members[("LEAFA", "NFET")] is members[("LEAFA", "RES")] is None
    assert len(members[("LEAFB", "NFET")]) == 1


def test_a_fold_that_was_not_verified_reports_null_members(tmp_path, monkeypatch):
    """The pair is still reported and named; which devices it folded is not."""
    monkeypatch.setattr(lvs_combine_lineage, "_reproduced", lambda *_: False)
    report = _multifinger(tmp_path, combine_devices=True)

    assert report["status"] == "match"
    assert [
        (row[side]["name"], row[side]["members"])
        for row in report["device_correspondence"]
        for side in ("reference", "layout")
    ] == [("1_M0", None), ("1", None), ("2", None), ("2", None)]
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_folding_a_device_of_unknown_membership_stays_unknown():
    """A verified fold cannot restore what an earlier one lost."""
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    resistor = kdb.DeviceClassResistor()
    resistor.name = "res"
    netlist.add(resistor)
    nets = [circuit.create_net(name) for name in ("A", "B")]
    for name in ("1", "2"):
        device = circuit.create_device(resistor, name)
        for terminal, net in enumerate(nets):
            device.connect_terminal(terminal, net)
    stamp_read_devices(netlist, [("TOP", "R", "1"), ("TOP", "R", "2")])
    known = netlist.dup()
    forget_members(circuit)

    for candidate in (known, netlist):
        combine_circuit_devices(candidate, "TOP")

    (folded,) = known.circuit_by_name("TOP").each_device()
    assert [m["source"]["instance"] for m in device_members(folded)] == ["R1", "R2"]
    (unknown,) = circuit.each_device()
    assert device_members(unknown) is None


def test_an_unverified_circuit_that_lost_no_device_hides_no_fold(tmp_path, monkeypatch):
    monkeypatch.setattr(lvs_combine_lineage, "_reproduced", lambda *_: False)
    netlist = ".subckt top d g s b\nM1 d g s b nfet W=5u L=0.15u\n.ends\n"
    report = _run(tmp_path, netlist, netlist, {"combine_devices": True})

    (row,) = report["device_correspondence"]
    assert _instances(row["layout"]) == _instances(row["reference"]) == ["M1"]


# --------------------------------------------------------------------------- #
# The card a device was read from
# --------------------------------------------------------------------------- #


def test_a_card_name_two_source_cards_were_converted_to_is_not_guessed(tmp_path):
    report = _run(
        tmp_path,
        ".subckt top d e g s b\nMa d g s b nfet W=1u L=0.15u\n"
        "Mb e g s b nfet W=1u L=0.15u\n.ends\n",
        ".subckt top d e g s b\n"
        "XM1 d g s b sky130_fd_pr__nfet_01v8 w=1u l=0.15u\n"
        "M1 e g s b nfet W=1u L=0.15u\n.ends\n",
        reference_extra={"form": "subckt-call"},
    )

    rows = report["device_correspondence"]
    assert [row["reference"]["name"] for row in rows] == ["1", "1"]
    assert [_instances(row["reference"]) for row in rows] == [[None], [None]]
    assert [_instances(row["layout"]) for row in rows] == [["MA"], ["MB"]]


def test_a_card_of_an_included_file_resolves(tmp_path):
    (tmp_path / "leaf.spice").write_text(_MULTIPLIER_REFERENCE)
    report = _run(
        tmp_path,
        _MULTIFINGER_LAYOUT,
        ".include leaf.spice\n",
        {"combine_devices": True},
        top="inv",
        reference_extra={"form": "subckt-call"},
    )

    (row,) = _rows_of(report, "INV", "XM1")
    assert _instances(row["layout"]) == ["M1", "M1B"]


def test_a_converted_layout_and_a_deck_x_card_name_their_own_cards(tmp_path):
    """``layout.form: "subckt-call"`` turns ``XM1`` into ``M1``; the deck's
    reader turns the ``X9`` resistor card into a device without conversion."""
    layout = """
.subckt top d g s b a c
XM1 d g s b sky130_fd_pr__nfet_01v8 w=1u l=0.15u
X9 a c b res_high_po r=3627.97760
.ends
"""
    reference = """
.subckt top d g s b a c
MREF d g s b nfet W=1u L=0.15u
RREF a c b 3627.97760 res_high_po
.ends
"""
    report = _run(
        tmp_path,
        layout,
        reference,
        layout_extra={"form": "subckt-call", "deck": "sky130"},
    )

    pairs = {
        _instances(row["reference"])[0]: _instances(row["layout"])[0]
        for row in report["device_correspondence"]
    }
    assert pairs == {"MREF": "XM1", "RREF": "X9"}


def test_one_parametrized_subckt_is_one_source_circuit(tmp_path):
    """KLayout reads ``leaf`` as one circuit per parameter set."""
    leaves = (
        ".subckt leaf d g s b w=1u\nM1 d g s b nfet W={w} L=0.15u\n.ends\n"
        ".subckt top a y vgnd\nX1 a y vgnd vgnd leaf w=2u\n"
        "X2 y a vgnd vgnd leaf w=3u\n.ends\n"
    )
    report = _run(tmp_path, leaves, leaves)

    assert report["status"] == "match"
    assert [row["reference"]["circuit"] for row in report["device_correspondence"]] == [
        "LEAF(W=2U)",
        "LEAF(W=3U)",
    ]
    assert len(_rows_of(report, "LEAF", "M1")) == 2


def test_a_re_created_device_keeps_what_it_was_in_its_input():
    """``options.compare_mos_flavour`` re-creates a device on another class."""
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    nfet = kdb.DeviceClassMOS4Transistor()
    nfet.name = "nfet"
    netlist.add(nfet)
    circuit.create_device(nfet, "1").set_property(MOS_FLAVOUR_PROPERTY, "nvt")
    stamp_read_devices(netlist, [("TOP", "M", "1")])

    split_layout_mos_flavours(netlist, True)

    (device,) = circuit.each_device()
    assert device.device_class().name == "nfet__nvt"
    (member,) = device_members(device) or ()
    assert (member["class"], member["source"]["instance"]) == ("nfet", "M1")


# --------------------------------------------------------------------------- #
# Availability, ordering, replay
# --------------------------------------------------------------------------- #


def test_repeating_a_request_repeats_the_rows_and_the_member_order(tmp_path):
    options = {"combine_devices": True, "flatten_layout": True}
    options["flatten_reference"] = True
    first, second = (
        _run(tmp_path, _LEAVES_LAYOUT, _LEAVES_REFERENCE, options) for _ in range(2)
    )

    rows = first["device_correspondence"]
    assert rows and rows == second["device_correspondence"]
    assert rows == sorted(
        rows,
        key=lambda r: [
            r[side][key]
            for side in ("reference", "layout")
            for key in ("circuit", "name", "class")
        ],
    )
    for side in (row[side] for row in rows for side in row):
        assert _names(side) == sorted(_names(side))


def test_a_mismatching_compare_still_reports_the_pairs_it_made(tmp_path):
    reference = _LEAVES_REFERENCE.replace("W=2u", "W=3u")
    report = _run(tmp_path, _LEAVES_LAYOUT, reference, {"combine_devices": True})

    assert report["status"] == "mismatch"
    assert (
        len(report["device_correspondence"]) == (report["counts"]["devices"]["matched"])
    )
    assert _rows_of(report, "LEAFA", "M1")
    assert not _rows_of(report, "LEAFB", "M1")


def test_rerun_skips_the_block_only_for_a_report_that_predates_it(tmp_path):
    report = _multifinger(tmp_path, combine_devices=True)
    path = tmp_path / "report.json"

    def _drift(document: dict[str, Any]) -> list[str]:
        path.write_text(json.dumps(document))
        return [entry["field"] for entry in rerun_lvs_report(str(path))["drift"]]

    assert _drift(report) == []
    older = {k: v for k, v in report.items() if k != "device_correspondence"}
    assert _drift(older) == []
    report["device_correspondence"][0]["layout"]["members"].pop()
    assert any(field.startswith("device_correspondence") for field in _drift(report))

"""``klt extract --safe-spice-names`` (issue #9207).

An extracted deck writes an anonymous net as ``\\$6``, a merged-label net as
``A|B`` and a device instance as ``M$1``. ngspice parses all three but its
control language cannot name them, so an external ``.control`` testbench
cannot measure an internal node voltage or a device current. The opt-in flag
renames every node and instance token of the written deck onto
``[A-Za-z0-9_]+`` as a final text pass, reports ``spice_name`` beside every
unchanged ``name``, lists the renames in an additive block, and leaves an
unflagged run byte-identical. These tests pin that contract end to end,
including the ngspice-47 proof and the ``--check --rerun`` replay.

Fixtures come from ``test_extract.py`` (the cross-module reuse
``test_extract_dead_metal_omit.py`` and friends already use); this file is
separate from it only because ``tests/test_extract.py`` sits at its
per-file line ratchet ceiling (``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import (
    rerun_extract_report,
    run_extract,
)
from klayout_tools.extract_report_canonicalize import (
    _canonicalize_extract_report_for_rerun_diff,
)
from test_extract import (
    _make_inverter_layout,
    _make_series_nmos_layout,
    _make_two_nmos_layout,
    _write_gds,
    _write_report,
)
from test_extract_top_cell_pins import _island

SAFE_RE = re.compile(r"[A-Za-z0-9_]+\Z")

#: Nodes per card prefix in the sky130 fixtures below (an ``M`` card's
#: model and parameters follow its four nodes; an ``R``/``C`` card's value
#: follows its two).
_NODE_COUNT = {"M": 4, "R": 2, "C": 2}


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """``tests/test_extract.py``'s own ``tmp_path`` override, repeated here
    for the same reason (issue #2659): seed a ``.git`` marker so the layout
    records a locatable ``scope: "repo"`` ``file`` envelope, which ``klt
    extract --check``/``--rerun`` resolve against."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _name_tokens(text: str) -> list[str]:
    """Every node and instance token of a written deck: ``.SUBCKT`` ports,
    ``.GLOBAL`` nets, each element card's instance token and nodes, and the
    ``=``-free tokens of a continuation line (parameters always carry one)."""
    tokens: list[str] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("*"):
            continue
        head = parts[0].upper()
        if head == ".SUBCKT":
            tokens += parts[2:]
        elif head == ".GLOBAL":
            tokens += parts[1:]
        elif parts[0].startswith("+"):
            tokens += [p for p in parts[1:] if "=" not in p]
        elif not parts[0].startswith("."):
            tokens.append(parts[0])
            tokens += parts[1 : 1 + _NODE_COUNT[parts[0][0]]]
    return tokens


def _make_collision_layout() -> kdb.Layout:
    """Two NMOS: the first one's gate carries the two labels ``A`` and ``B``
    (merged net ``A|B``) and its source the single label ``A_B`` -- the
    rename of the first lands on the second."""
    layout = _make_two_nmos_layout()
    top = layout.top_cell()
    labels = layout.layer(67, 5)
    for shape in top.shapes(labels).each():
        text = shape.text
        if text.string == "AG":
            text.string = "A"
            shape.text = text
            top.shapes(labels).insert(kdb.Text("B", kdb.Trans(1050, 1100)))
        elif text.string == "AS":
            text.string = "A_B"
            shape.text = text
    return layout


def _extract(path: str, out: Path, **kwargs) -> dict:
    return run_extract(path, "sky130", output=str(out), **kwargs)


# --------------------------------------------------------------------------- #
# flag off: preserve the written names
# --------------------------------------------------------------------------- #


def test_flag_off_preserves_the_written_names_and_cards(tmp_path):
    """With the flag off, keep the original report and SPICE card spellings."""
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    report = _extract(path, tmp_path / "series.spice")

    assert "safe_spice_names" not in report
    assert all("spice_name" not in net for net in report["nets"])
    assert all("spice_name" not in device for device in report["devices"])
    text = (tmp_path / "series.spice").read_text()
    deck, trailer, _ = text.partition("\n* klt-port-labels-v2 ")
    assert trailer
    assert deck == (
        "* extracted by klt extract --deck sky130\n"
        "\n"
        "* cell TOP\n"
        "* pin A1\n"
        "* pin A2\n"
        "* pin VGND\n"
        "* pin Y\n"
        "* pin vsubs\n"
        ".SUBCKT TOP A1 A2 VGND Y vsubs\n"
        "* device instance $1 r0 *1 1,0.5 nfet\n"
        "M$1 \\$2 A1 VGND vsubs nfet L=0.4U W=1U AS=0.8P AD=0.8P PS=3.6U PD=3.6U\n"
        "* device instance $2 r0 *1 7,0.5 nfet\n"
        "M$2 Y A2 \\$2 vsubs nfet L=0.4U W=1U AS=0.8P AD=0.8P PS=3.6U PD=3.6U\n"
        ".ENDS TOP\n"
    )


def test_flag_on_changes_no_count_digest_or_original_name(tmp_path):
    """With the flag, only names in the deck change: every count, the
    numbering-independent digest and every original ``name`` stay put."""
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    off = _extract(path, tmp_path / "off.spice")
    on = _extract(path, tmp_path / "on.spice", safe_spice_names=True)

    for key in ("device_count", "net_count", "pin_count", "device_counts"):
        assert on[key] == off[key]
    assert on["netlist_normalized_sha256"] == off["netlist_normalized_sha256"]
    assert on["netlist_sha256"] != off["netlist_sha256"]
    assert [n["name"] for n in on["nets"]] == [n["name"] for n in off["nets"]]
    assert [d["name"] for d in on["devices"]] == [d["name"] for d in off["devices"]]
    assert [d["nets"] for d in on["devices"]] == [d["nets"] for d in off["devices"]]
    assert on["warnings"] == off["warnings"]


# --------------------------------------------------------------------------- #
# flag on: the deck
# --------------------------------------------------------------------------- #


def test_every_node_and_instance_token_matches_the_safe_pattern(tmp_path):
    """A regex over the node and instance tokens of the cards, not by eye:
    an anonymous ``\\$N``, a merged-label ``A|B``, a ``Y$1`` port alias and
    ``M$N`` instances all land on ``[A-Za-z0-9_]+``."""
    series = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    inverter = _write_gds(
        _make_inverter_layout(extra_a_label="B"), tmp_path / "inv.gds"
    )
    for path, stem in ((series, "series"), (inverter, "inv")):
        _extract(path, tmp_path / f"{stem}.spice", safe_spice_names=True)
        text = (tmp_path / f"{stem}.spice").read_text()
        assert [t for t in _name_tokens(text) if not SAFE_RE.match(t)] == []
    series_text = (tmp_path / "series.spice").read_text()
    assert ".SUBCKT TOP A1 A2 VGND Y vsubs" in series_text.splitlines()
    assert "M_1 n_2 A1 VGND vsubs nfet L=0.4U W=1U AS=0.8P AD=0.8P PS=3.6U PD=3.6U" in (
        series_text.splitlines()
    )
    assert "M_2 Y A2 n_2 vsubs nfet L=0.4U W=1U AS=0.8P AD=0.8P PS=3.6U PD=3.6U" in (
        series_text.splitlines()
    )
    inverter_text = (tmp_path / "inv.spice").read_text()
    assert ".SUBCKT TOP A_B VGND VPB VPWR Y Y_1 vsubs" in inverter_text.splitlines()
    assert "* device instance $1 r0 *1 1,0.5 nfet" in inverter_text.splitlines()


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"top_cell_pins_only": True},
        {"def_pins": {"A", "B", "VGND", "VPB", "VPWR"}},
        {"declared_pins": {"A", "B", "VGND", "VPB", "VPWR"}},
        {"declared_pins": {"A", "B"}, "rename_declared_pins": True},
        {"declared_pins": {"A", "B"}, "tie_declared_pins": True},
        {"declared_pins": {"A", "B"}, "tie_declared_pins": True, "parasitics": True},
    ],
)
def test_duplicate_net_spice_names_identify_the_physical_drains(tmp_path, options):
    path = _write_gds(_make_inverter_layout(extra_a_label="B"), tmp_path / "inv.gds")
    out = tmp_path / "inv.spice"
    report = _extract(path, out, safe_spice_names=True, **options)
    text = out.read_text()
    assert all(SAFE_RE.fullmatch(token) for token in _name_tokens(text))
    assert report["safe_spice_names"]["nets"]["Y$1"] == "Y_1"

    # Match each physical Y label to its MOS drain, following the series
    # resistor to the reported hub when parasitic extraction split the node.
    drains = {
        card[5]: card[1]
        for card in map(str.split, text.splitlines())
        if card and card[0].startswith("M")
    }
    if options.get("parasitics"):
        hubs = {
            card[1]: card[2]
            for card in map(str.split, text.splitlines())
            if card and card[0].startswith("R")
        }
        drains = {model: hubs[leg] for model, leg in drains.items()}
    assert set(drains.values()) == {"Y", "Y_1"}
    assert {
        net["label_positions_um"][0]["y_um"]: net["spice_name"]
        for net in report["nets"]
        if net["name"] == "Y"
    } == {0.5: drains["nfet"], 2.5: drains["pfet"]}


def test_top_port_keeps_its_bare_name_when_an_island_shares_its_label(tmp_path):
    report = _island(
        tmp_path,
        "VPWR",
        with_device=True,
        top_cell_pins_only=True,
        safe_spice_names=True,
    )
    assert {
        n["pin"]: n["spice_name"] for n in report["nets"] if n["name"] == "VPWR"
    } == {True: "VPWR", False: "VPWR_1"}
    lines = (tmp_path / "island.spice").read_text().splitlines()
    header = next(line for line in lines if line.startswith(".SUBCKT")).split()
    assert "VPWR" in header and "VPWR_1" not in header
    assert any("VPWR_1" in line.split() for line in lines if line.startswith("M"))


def test_tied_port_cannot_take_an_internal_nets_safe_name(tmp_path):
    layout = _make_inverter_layout(extra_a_label="D-S")
    labels = layout.top_cell().shapes(layout.layer(67, 5))
    for shape in labels.each():
        label = shape.text
        if label.string == "Y" and label.y == 2500:
            label.string = "D_S"
            shape.text = label
    path = _write_gds(layout, tmp_path / "tie.gds")
    out = tmp_path / "tie.spice"
    report = _extract(
        path,
        out,
        safe_spice_names=True,
        declared_pins={"A", "D-S"},
        tie_declared_pins=True,
    )
    assert report["safe_spice_names"]["nets"]["D-S"] == "D_S_dup1"
    assert "D-S" in report["safe_spice_names"]["collisions"]
    cards = out.read_text().splitlines()
    assert any(line.startswith("M_2 D_S ") for line in cards)
    assert "Rtie_D_S D_S_dup1 A 1u" in cards


def test_duplicate_alias_skips_a_spelling_used_by_a_tie_port(tmp_path):
    path = _write_gds(_make_inverter_layout(extra_a_label="Y$1"), tmp_path / "inv.gds")
    out = tmp_path / "inv.spice"
    report = _extract(
        path,
        out,
        safe_spice_names=True,
        declared_pins={"A", "Y$1"},
        tie_declared_pins=True,
    )
    assert {n["spice_name"] for n in report["nets"] if n["name"] == "Y"} == {"Y", "Y_2"}
    lines = out.read_text().splitlines()
    assert ".SUBCKT TOP A Y_1" in lines
    assert "Rtie_Y_1 Y_1 A 1u" in lines
    assert any(line.startswith("M_2 Y_2 ") for line in lines)


def test_models_parameters_and_comments_stay_as_written(tmp_path):
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    _extract(path, tmp_path / "series.spice", safe_spice_names=True)

    lines = (tmp_path / "series.spice").read_text().splitlines()
    assert "* pin vsubs" in lines
    assert "* device instance $1 r0 *1 1,0.5 nfet" in lines
    assert ".ENDS TOP" in lines
    [card] = [line for line in lines if line.startswith("M_1")]
    assert card.split()[5:] == [
        "nfet",
        "L=0.4U",
        "W=1U",
        "AS=0.8P",
        "AD=0.8P",
        "PS=3.6U",
        "PD=3.6U",
    ]


def test_parasitics_legs_hubs_and_instances_follow_their_nets(tmp_path):
    """A ``--parasitics`` deck moves terminals onto ``<net>__t<i>`` legs; the
    legs and the hubs rename consistently with the net they join, and every
    R/C/M instance token is safe."""
    path = _write_gds(_make_inverter_layout(extra_a_label="B"), tmp_path / "inv.gds")
    report = _extract(
        path, tmp_path / "inv.spice", parasitics=True, safe_spice_names=True
    )
    text = (tmp_path / "inv.spice").read_text()

    assert [t for t in _name_tokens(text) if not SAFE_RE.match(t)] == []
    assert ".GLOBAL" not in text  # `vsubs` is a port here (#11838)
    assert (
        "M_1 Y__t0 A_B__t0 VGND__t0 vsubs nfet L=0.4U W=1U AS=0.8P AD=0.8P PS=3.6U"
        in text.splitlines()
    )
    assert "RA_B_t0 A_B__t0 A_B 163.05" in text.splitlines()
    assert "CY_dup1 Y_1 vsubs 9.028e-17" in text.splitlines()
    # The second ``Y`` island's leg is named after the deck's ``Y$1`` (issue
    # #9557), so it follows that net's rename too.
    resistors = [line.split()[1:3] for line in text.splitlines() if line[:1] == "R"]
    assert resistors.count(["Y_1__t0", "Y_1"]) == 1
    assert report["safe_spice_names"]["nets"] == {
        "A|B": "A_B",
        "A|B__t0": "A_B__t0",
        "A|B__t1": "A_B__t1",
        "Y$1": "Y_1",
        "Y$1__t0": "Y_1__t0",
    }


def test_a_rename_landing_on_an_existing_name_is_suffixed_and_listed(tmp_path):
    path = _write_gds(_make_collision_layout(), tmp_path / "coll.gds")
    report = _extract(path, tmp_path / "coll.spice", safe_spice_names=True)

    nets = {net["name"]: net["spice_name"] for net in report["nets"]}
    assert nets["A|B"] == "A_B_dup1"
    assert nets["A_B"] == "A_B"
    assert report["safe_spice_names"]["collisions"] == ["A|B"]
    text = (tmp_path / "coll.spice").read_text()
    assert [t for t in _name_tokens(text) if not SAFE_RE.match(t)] == []
    assert "A_B_dup1" in text and "A_B " in text


# --------------------------------------------------------------------------- #
# flag on: the report
# --------------------------------------------------------------------------- #


def test_report_carries_spice_name_beside_every_unchanged_name(tmp_path):
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    report = _extract(path, tmp_path / "series.spice", safe_spice_names=True)

    nets = {net["name"]: net for net in report["nets"]}
    assert nets["\\$2"]["spice_name"] == "n_2"
    for name in ("A1", "A2", "VGND", "Y", "vsubs"):
        assert nets[name]["spice_name"] == name
    devices = {device["name"]: device for device in report["devices"]}
    assert devices["$1"]["spice_name"] == "_1"
    assert devices["$2"]["spice_name"] == "_2"
    assert list(devices["$1"]) == [
        "name",
        "spice_name",
        "class",
        "nets",
        "params",
        "instance_path",
    ]
    assert report["safe_spice_names"] == {
        "nets": {"\\$2": "n_2"},
        "devices": {"$1": "_1", "$2": "_2"},
        "instances": {"M$1": "M_1", "M$2": "M_2"},
        "collisions": [],
    }


def test_a_fully_labelled_layout_renames_only_its_instances(tmp_path):
    """Every net labelled: each ``nets[].spice_name`` equals its ``name`` and
    the block's ``nets`` is empty, while the ``$<n>`` instances still rename."""
    path = _write_gds(_make_two_nmos_layout(), tmp_path / "two.gds")
    report = _extract(path, tmp_path / "two.spice", safe_spice_names=True)

    assert all(net["spice_name"] == net["name"] for net in report["nets"])
    assert report["safe_spice_names"] == {
        "nets": {},
        "devices": {"$1": "_1", "$2": "_2"},
        "instances": {"M$1": "M_1", "M$2": "M_2"},
        "collisions": [],
    }


# --------------------------------------------------------------------------- #
# --check --rerun
# --------------------------------------------------------------------------- #


def test_rerun_replays_the_flag_from_the_block_and_reproduces_the_deck(tmp_path):
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    committed = _extract(path, tmp_path / "series.spice", safe_spice_names=True)
    report_path = tmp_path / "series.extract.json"
    _write_report(report_path, committed)

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["safe_spice_names"] == committed["safe_spice_names"]
    assert result["fresh"]["netlist_sha256"] == committed["netlist_sha256"]
    assert result["fresh"]["nets"] == committed["nets"]


def test_rerun_of_an_unflagged_report_still_runs_unflagged(tmp_path):
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    committed = _extract(path, tmp_path / "series.spice")
    report_path = tmp_path / "series.extract.json"
    _write_report(report_path, committed)

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert "safe_spice_names" not in result["fresh"]


def test_a_report_stripped_of_its_block_no_longer_replays_the_flag(tmp_path):
    """The block is the echo: a flagged report with the block removed reruns
    unflagged and drifts on the very fields the flag adds."""
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    committed = _extract(path, tmp_path / "series.spice", safe_spice_names=True)
    del committed["safe_spice_names"]
    report_path = tmp_path / "stripped.extract.json"
    _write_report(report_path, committed)

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "drifted"
    assert {entry["field"] for entry in result["drift"]} == {
        "netlist_sha256",
        "devices.0.spice_name",
        "devices.1.spice_name",
        *[f"nets.{i}.spice_name" for i in range(len(committed["nets"]))],
    }


def test_rerun_diff_canonicalizes_spice_name_with_the_anonymous_number(tmp_path):
    """Issue #1559's guarantee holds for a flagged report too: two reports
    that differ only in the anonymous ``\\$N`` numbering compare equal once
    canonicalized, ``spice_name`` and the block included."""
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    report = _extract(path, tmp_path / "series.spice", safe_spice_names=True)
    renumbered = json.loads(
        json.dumps(report).replace("\\$2", "\\$7").replace("n_2", "n_7")
    )

    assert _canonicalize_extract_report_for_rerun_diff(report) == (
        _canonicalize_extract_report_for_rerun_diff(renumbered)
    )

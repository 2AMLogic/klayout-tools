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
# flag off: byte-identical
# --------------------------------------------------------------------------- #


def test_flag_off_leaves_report_and_deck_byte_identical(tmp_path):
    """Without the flag nothing changes: no block, no ``spice_name``, and the
    deck is exactly what the writer produced before the flag existed."""
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    report = _extract(path, tmp_path / "series.spice")

    assert "safe_spice_names" not in report
    assert all("spice_name" not in net for net in report["nets"])
    assert all("spice_name" not in device for device in report["devices"])
    assert (tmp_path / "series.spice").read_text() == (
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
    legs, the hubs and the ``.GLOBAL`` net rename consistently with the net
    they join, and every R/C/M instance token is safe."""
    path = _write_gds(_make_inverter_layout(extra_a_label="B"), tmp_path / "inv.gds")
    report = _extract(
        path, tmp_path / "inv.spice", parasitics=True, safe_spice_names=True
    )
    text = (tmp_path / "inv.spice").read_text()

    assert [t for t in _name_tokens(text) if not SAFE_RE.match(t)] == []
    assert ".GLOBAL vsubs" in text.splitlines()
    assert (
        "M_1 Y__t0 A_B__t0 VGND__t0 vsubs nfet L=0.4U W=1U AS=0.8P AD=0.8P PS=3.6U"
        in text.splitlines()
    )
    assert "RA_B_t0 A_B__t0 A_B 163.05" in text.splitlines()
    assert "CY_dup1 Y_1 vsubs 9.028e-17" in text.splitlines()
    assert report["safe_spice_names"]["nets"] == {
        "A|B": "A_B",
        "A|B__t0": "A_B__t0",
        "A|B__t1": "A_B__t1",
        "Y$1": "Y_1",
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

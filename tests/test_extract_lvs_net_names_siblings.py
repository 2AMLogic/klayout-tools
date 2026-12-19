"""Same-named sibling nets in ``klt extract --net-names-from-lvs`` (#9342).

Every sibling copy of an instanced sub-circuit's ``y`` pin extracts under one
display name, so ``net_correspondence[]`` could not say which of them a
reference name belongs to and the rename pass refused the whole report
(``lvs_report_net_ambiguous``, #9334). Each row now carries the attachment
list of its own net (``layout_structural_id``), and the pass renames the
sibling wired that way.

End-to-end over a real six-inverter layout, its own ``klt lvs`` report and the
CLI; the rename pass is unit-tested in ``tests/test_extract_lvs_net_names_unit.py``
and the rest of the end-to-end flow in ``tests/test_extract_lvs_net_names.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.extract_lvs_net_names_fixtures import (
    _PITCH_NM,
    _SIBLING_OUTPUTS,
    device_cards,
    lvs_report,
    make_siblings,
    sibling_outputs,
    sibling_reference,
    subckt_ports,
    write_gds,
)
from klayout_tools.cli import main
from klayout_tools.extract import run_extract


@pytest.fixture(scope="module")
def siblings(tmp_path_factory) -> dict:
    """Six inverters whose outputs all extract as ``y``: the unflagged
    extraction, and its own ``klt lvs`` report against a reference that
    names each output ``OUT<i>``."""
    root = tmp_path_factory.mktemp("lvs-net-name-siblings")
    gds = write_gds(make_siblings(), root / "siblings.gds")
    plain = run_extract(gds, "sky130", output=str(root / "siblings.spice"))
    reference = sibling_reference(plain, root / "ref.spice")
    return {
        "gds": gds,
        "plain": plain,
        "root": root,
        "lvs": lvs_report(gds, reference, root / "siblings.lvs.json"),
    }


def _sibling_rows(report_path: str) -> list[dict]:
    document = json.loads(Path(report_path).read_text())
    return [r for r in document["net_correspondence"] if r["layout"] == "y"]


def test_lvs_pairs_the_siblings_and_the_identity_names_each_one(siblings):
    """The report shape #9342 is about. Six rows all say ``layout: "y"`` and
    all collapse onto one ``layout_id`` (the ordinal is keyed on the name) --
    yet each row carries the attachment list of its own sibling, and that
    identity is exactly the wiring of the inverter whose reference name the
    row pairs it with."""
    plain = siblings["plain"]
    assert sorted(sibling_outputs(plain["devices"]).items()) == [
        (f"IN{i}", "y") for i in range(6)
    ], "the fixture's six outputs must all extract as y"
    rows = _sibling_rows(siblings["lvs"])
    assert len(rows) == 6
    assert {row["reference"] for row in rows} == set(_SIBLING_OUTPUTS)
    assert len({row["layout_id"] for row in rows}) == 1, "one ordinal for six nets"

    # Stage i's output net is the y-terminal of both devices gated IN<i>.
    attachments: dict[str, list[str]] = {}
    for device in plain["devices"]:
        gate = device["nets"]["g"]
        if gate.startswith("IN"):
            attachments.setdefault(gate, []).extend(
                f"{device['name']}.{terminal}"
                for terminal, net in device["nets"].items()
                if net == "y"
            )
    assert {row["reference"]: row["layout_structural_id"] for row in rows} == {
        f"OUT{i}": ",".join(sorted(attachments[f"IN{i}"])) for i in range(6)
    }
    # The reference side is identified the same way, off its own devices.
    assert len({row["reference_structural_id"] for row in rows}) == 6
    assert all(row["pin"] for row in rows)


def test_siblings_share_a_circuit_and_each_anchors_its_own_output(siblings):
    """#9810: what the ids cannot say. The six ``y`` rows still share one
    layout circuit -- the ordinal and the name collapse them -- but each row's
    ``layout_anchor`` is a drawn shape of *its own* net: the drain contact of
    the inverter whose reference name the row pairs it with, six distinct
    boxes one stage pitch apart. The reference is a netlist, so it has none."""
    rows = sorted(_sibling_rows(siblings["lvs"]), key=lambda row: row["reference"])
    assert [row["reference"] for row in rows] == sorted(_SIBLING_OUTPUTS)
    assert {(row["layout_circuit"], row["reference_circuit"]) for row in rows} == {
        ("TOP", "TOP")
    }
    assert all(row["reference_anchor"] is None for row in rows)

    anchors = [row["layout_anchor"] for row in rows]
    assert len({json.dumps(anchor, sort_keys=True) for anchor in anchors}) == 6
    for index, anchor in enumerate(anchors):
        # Stage ``index``'s drain: a li1 strip from its NMOS to its PMOS pad.
        x0 = index * _PITCH_NM
        drain = kdb.Box(x0 + 1600, 200, x0 + 2000, 2800)
        box = kdb.Box(
            *(
                round(anchor["bbox_um"][side] * 1000)
                for side in ("left", "bottom", "right", "top")
            )
        )
        assert (anchor["cell"], anchor["layer"], anchor["datatype"]) == ("TOP", 66, 44)
        assert box.inside(drain), (index, anchor)


def test_same_named_siblings_take_their_own_reference_names(siblings):
    """``klt extract --net-names-from-lvs`` renames each of the six ``y``
    nets to the reference name LVS proved for *that* sibling -- the exact
    pairing, read back off each inverter's own gate -- and nothing is left
    under the shared name."""
    report = run_extract(
        siblings["gds"],
        "sky130",
        output=str(siblings["root"] / "siblings.ref.spice"),
        lvs_report=siblings["lvs"],
    )

    assert sibling_outputs(report["devices"]) == {f"IN{i}": f"OUT{i}" for i in range(6)}
    named = {net["name"]: net["pin"] for net in report["nets"]}
    assert all(named[out] for out in _SIBLING_OUTPUTS), "each is still a pin"
    assert "y" not in named
    block = report["net_names_from_lvs"]
    assert block["renamed_count"] == 6
    assert block["renamed_sample"] == [
        {"from": "y", "to": out} for out in sorted(_SIBLING_OUTPUTS)[:5]
    ]
    assert block["unapplied"] == {
        "no_reference": 0,
        "heuristic": 0,
        "other_circuit": 0,
    }

    # One spelling everywhere: the written deck has no y / y$N token left,
    # and the .SUBCKT header carries the six distinct ports in their place.
    cards = device_cards(report["netlist_path"])
    assert not any(re.search(r"(^|\s)y(\$[0-9]+)?(\s|$)", card) for card in cards)
    ports = subckt_ports(cards)
    assert set(_SIBLING_OUTPUTS) <= set(ports) and not any(
        p.startswith("y") for p in ports
    )
    assert len(ports) == len(set(ports))


@pytest.mark.parametrize(
    ("rewrite", "message"),
    [
        (lambda row: row.pop("layout_structural_id"), "no structural identity"),
        (
            lambda row: row.__setitem__("layout_structural_id", "STALE.d"),
            "none of them has",
        ),
    ],
    ids=["report-without-identity", "report-for-another-extraction"],
)
def test_siblings_without_a_resolving_identity_are_refused(
    siblings, capsys, rewrite, message
):
    """The #9334 refusal is kept wherever the identity does not resolve: a
    report from before #9342 (no identity) and one from another extraction
    (an identity none of the siblings has) both exit 1 with
    ``lvs_report_net_ambiguous``, and nothing is written."""
    document = json.loads(Path(siblings["lvs"]).read_text())
    for row in document["net_correspondence"]:
        if row["layout"] == "y":
            rewrite(row)
    report_path = siblings["root"] / "unresolved.lvs.json"
    report_path.write_text(json.dumps(document))
    output = siblings["root"] / "unresolved.spice"
    assert (
        main(
            [
                "extract",
                siblings["gds"],
                "--deck",
                "sky130",
                "-o",
                str(output),
                "--net-names-from-lvs",
                str(report_path),
                "--format",
                "json",
            ]
        )
    ) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "lvs_report_net_ambiguous"
    assert "6 nets of 'TOP' are named 'y'" in error["message"]
    assert message in error["message"]
    assert "no net was renamed" in error["message"]
    assert not output.exists()

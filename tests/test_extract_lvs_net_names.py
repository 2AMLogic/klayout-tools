"""Reference net names from an LVS correspondence in ``klt extract`` (#9334).

``klt extract`` names an unlabelled net with KLayout's ``$N`` placeholder, and
that numbering is not a contract across a layout regeneration (#1063). A flow
that wants design-level net names after LVS therefore kept an alias table
keyed on those spellings, and a regenerated layout silently rewired it: every
alias still resolved, just to a net that was no longer the one meant.
``--net-names-from-lvs`` replays ``klt lvs``'s own ``net_correspondence[]``
onto the extraction instead, so each layout is extracted with the pairing LVS
proved for *it*.

End-to-end over real layouts, ``klt lvs`` reports and the CLI; the report
reader and the rename pass are unit-tested beside this in
``tests/test_extract_lvs_net_names_unit.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.extract_lvs_net_names_fixtures import (
    _REFERENCE_NODES,
    _SIBLING_OUTPUTS,
    chain_outputs,
    device_cards,
    lvs_report,
    make_chain,
    make_siblings,
    reference_netlist,
    sibling_outputs,
    sibling_reference,
    subckt_ports,
    write_gds,
)
from klayout_tools._digest import sha256_file
from klayout_tools.cli import main
from klayout_tools.extract import run_extract


@pytest.fixture(scope="module")
def chain(tmp_path_factory) -> dict:
    """Both layouts, the plain one's unflagged report, and each one's own
    ``klt lvs`` report against a common reference."""
    root = tmp_path_factory.mktemp("lvs-net-names")
    layouts = {
        "plain": write_gds(make_chain(kdb.Trans.R0), root / "plain.gds"),
        "rotated": write_gds(make_chain(kdb.Trans.R90), root / "rotated.gds"),
    }
    plain = run_extract(layouts["plain"], "sky130", output=str(root / "plain.spice"))
    reference = reference_netlist(plain, root / "ref.spice")
    reports = {
        name: lvs_report(gds, reference, root / f"{name}.lvs.json")
        for name, gds in layouts.items()
    }
    return {"layouts": layouts, "plain": plain, "lvs": reports, "root": root}


def _extract_with_report(chain, name: str, output: str) -> dict:
    return run_extract(
        chain["layouts"][name], "sky130", output=output, lvs_report=chain["lvs"][name]
    )


def test_a_regenerated_layout_keeps_the_reference_net_names(chain):
    """The two drawings have identical connectivity and both match the same
    reference, and ``klt lvs`` pairs each internal node with the right
    ``N<i>`` -- but KLayout numbers those nodes differently, so a ``$N``
    shared by both extractions is a *different* stage in each. Extracted with
    its own report, each layout instead carries the reference names, and the
    two netlists agree."""
    plain_nodes = chain_outputs(chain["plain"]["devices"])
    rotated = run_extract(chain["layouts"]["rotated"], "sky130")
    rotated_nodes = chain_outputs(rotated["devices"])
    assert plain_nodes != rotated_nodes
    # A stale alias table keyed on `$N` resolves on both layouts, and at least
    # one of its entries now names another stage: the silent rewiring.
    shared = set(plain_nodes) & set(rotated_nodes)
    assert any(
        plain_nodes.index(name) != rotated_nodes.index(name) for name in shared
    ), (plain_nodes, rotated_nodes)
    assert set(_REFERENCE_NODES).isdisjoint(plain_nodes + rotated_nodes)

    renamed = {
        name: _extract_with_report(
            chain, name, str(chain["root"] / f"{name}.ref.spice")
        )
        for name in chain["layouts"]
    }

    for name, report in renamed.items():
        anonymous = plain_nodes if name == "plain" else rotated_nodes
        names = {net["name"] for net in report["nets"]}
        assert set(_REFERENCE_NODES) <= names
        assert not any("\\" in net_name for net_name in names), names
        # Every other net keeps the name the unflagged run gave it.
        assert names - set(_REFERENCE_NODES) == {
            net["name"] for net in chain["plain"]["nets"]
        } - set(plain_nodes)
        block = report["net_names_from_lvs"]
        assert block["renamed_count"] == len(_REFERENCE_NODES)
        assert block["renamed_sample"] == [
            {"from": spelling, "to": node}
            for spelling, node in sorted(zip(anonymous, _REFERENCE_NODES, strict=True))
        ]
        assert block["unapplied"] == {
            "no_reference": 0,
            "heuristic": 0,
            "other_circuit": 0,
        }
        assert block["report_sha256"] == sha256_file(chain["lvs"][name])

    # One spelling everywhere, and the same netlist from either drawing --
    # the written decks differ only in their placement comments.
    plain, rotated = renamed["plain"], renamed["rotated"]
    assert [(d["class"], d["nets"]) for d in plain["devices"]] == [
        (d["class"], d["nets"]) for d in rotated["devices"]
    ]
    assert [(n["name"], n["pin"]) for n in plain["nets"]] == [
        (n["name"], n["pin"]) for n in rotated["nets"]
    ]
    cards = device_cards(plain["netlist_path"])
    assert cards == device_cards(rotated["netlist_path"])
    ports = subckt_ports(cards)
    assert ports[0] == "A" and ports[-1] == "Y"
    for node in _REFERENCE_NODES:
        # An internal node: wired on device cards, never a port.
        assert sum(node in card.split() for card in cards if card.startswith("M")) >= 2
        assert node not in ports


def test_renamed_names_reach_the_parasitics_report_and_spef(chain):
    """The rename runs before the parasitics passes, so the per-net model,
    its synthesized leg/hub nets and the SPEF are keyed on the reference
    name, and no ``$N`` spelling survives anywhere a caller reads one."""
    spef = chain["root"] / "plain.spef"
    report = run_extract(
        chain["layouts"]["plain"],
        "sky130",
        output=str(chain["root"] / "plain.pex.spice"),
        parasitics=True,
        spef_output=str(spef),
        lvs_report=chain["lvs"]["plain"],
    )

    parasitic = {net["net"] for net in report["parasitics"]["nets"]}
    assert set(_REFERENCE_NODES) <= parasitic
    spelled = set(parasitic)
    for net in report["parasitics"]["nets"]:
        spelled.add(net["hub_net"])
        spelled.update(terminal["leg_net"] for terminal in net["terminals"])
    spelled.update(net["name"] for net in report["nets"])
    spelled.update(
        name for device in report["devices"] for name in device["nets"].values()
    )
    assert not any(name.startswith("\\$") for name in spelled), sorted(spelled)

    spef_text = spef.read_text()
    for node in _REFERENCE_NODES:
        assert f"*D_NET {node} " in spef_text
    assert "\\$" not in spef_text


def test_without_the_option_nothing_is_renamed_or_reported(chain):
    """The default is byte-identical to before the flag: no block, and the
    anonymous spellings exactly as the unflagged run reports them."""
    report = run_extract(
        chain["layouts"]["plain"], "sky130", output=str(chain["root"] / "plain2.spice")
    )
    assert "net_names_from_lvs" not in report
    assert [net["name"] for net in report["nets"]] == [
        net["name"] for net in chain["plain"]["nets"]
    ]
    assert chain_outputs(report["devices"]) == chain_outputs(chain["plain"]["devices"])
    assert device_cards(report["netlist_path"]) == device_cards(
        chain["plain"]["netlist_path"]
    )


def test_cli_flag_renames_in_json_and_text(chain, capsys):
    gds = chain["layouts"]["rotated"]
    argv = [
        "extract",
        gds,
        "--deck",
        "sky130",
        "-o",
        str(chain["root"] / "cli.spice"),
        "--net-names-from-lvs",
        chain["lvs"]["rotated"],
    ]
    assert main([*argv, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert {net["name"] for net in report["nets"]} >= set(_REFERENCE_NODES)
    assert report["net_names_from_lvs"]["renamed_count"] == len(_REFERENCE_NODES)

    assert (
        main([*argv, "-o", str(chain["root"] / "cli2.spice"), "--format", "text"]) == 0
    )
    text = capsys.readouterr().out
    assert f"net_names_from_lvs: {len(_REFERENCE_NODES)} net(s) renamed" in text
    for node in _REFERENCE_NODES:
        assert f"-> {node}" in text


#: The ``warnings[]`` entry a flagged run that renamed nothing gets (issue
#: #9371); a run that renamed at least one net never emits it.
_ZERO_RENAME_WARNING = "--net-names-from-lvs: no net was renamed"


def _report_variant(chain, edit) -> str:
    """A copy of the plain layout's own LVS report with ``edit`` applied to
    its document, written beside it for ``--net-names-from-lvs``."""
    document = json.loads(Path(chain["lvs"]["plain"]).read_text())
    edit(document)
    path = chain["root"] / f"plain.{edit.__name__}.lvs.json"
    path.write_text(json.dumps(document))
    return str(path)


def _empty_correspondence(document) -> None:
    document["net_correspondence"] = []


def _every_row_heuristic(document) -> None:
    for row in document["net_correspondence"]:
        row["heuristic"] = True


def _every_row_already_agrees(document) -> None:
    for row in document["net_correspondence"]:
        row["reference"] = row["layout"]


def _unapply_two_rows(document) -> None:
    """One row guessed (``heuristic``) and one with no reference name: the
    other two renames still apply."""
    for row in document["net_correspondence"]:
        if row["reference"] == "N1":
            row["heuristic"] = True
        elif row["reference"] == "N2":
            row["reference"] = None


@pytest.mark.parametrize(
    ("edit", "heuristic_rows"),
    [
        (_empty_correspondence, lambda rows: 0),
        (_every_row_heuristic, lambda rows: rows),
        (_every_row_already_agrees, lambda rows: 0),
    ],
    ids=["empty-correspondence", "all-rows-unapplied", "names-already-agree"],
)
def test_a_report_that_renames_nothing_warns_and_still_exits_zero(
    chain, capsys, edit, heuristic_rows
):
    """The flag was given, the report is a valid match, and yet no net took
    a reference name. That is not an error (exit 0, names unchanged), but it
    is exactly one ``warnings[]`` entry naming the ``unapplied`` tallies --
    additive to the unrelated warnings the layout itself raises."""
    baseline = run_extract(
        chain["layouts"]["plain"],
        "sky130",
        output=str(chain["root"] / "unflagged.spice"),
    )
    assert not any(
        "--net-names-from-lvs" in warning for warning in baseline["warnings"]
    )
    rows = len(
        json.loads(Path(chain["lvs"]["plain"]).read_text())["net_correspondence"]
    )
    unapplied = {
        "no_reference": 0,
        "heuristic": heuristic_rows(rows),
        "other_circuit": 0,
    }
    argv = [
        "extract",
        chain["layouts"]["plain"],
        "--deck",
        "sky130",
        "--net-names-from-lvs",
        _report_variant(chain, edit),
    ]

    assert (
        main([*argv, "-o", str(chain["root"] / "zero.spice"), "--format", "json"]) == 0
    )
    report = json.loads(capsys.readouterr().out)
    block = report["net_names_from_lvs"]
    assert block["renamed_count"] == 0
    assert block["renamed_sample"] == []
    assert block["unapplied"] == unapplied
    assert [net["name"] for net in report["nets"]] == [
        net["name"] for net in baseline["nets"]
    ]
    assert device_cards(report["netlist_path"]) == device_cards(
        baseline["netlist_path"]
    )
    zero_rename = [
        warning
        for warning in report["warnings"]
        if warning.startswith(_ZERO_RENAME_WARNING)
    ]
    assert len(zero_rename) == 1
    assert (
        f"no_reference 0, heuristic {unapplied['heuristic']}, other_circuit 0"
        in zero_rename[0]
    )
    assert "net names are unchanged" in zero_rename[0]
    assert [
        warning
        for warning in report["warnings"]
        if not warning.startswith(_ZERO_RENAME_WARNING)
    ] == baseline["warnings"]

    assert (
        main([*argv, "-o", str(chain["root"] / "zero-text.spice"), "--format", "text"])
        == 0
    )
    assert _ZERO_RENAME_WARNING in capsys.readouterr().out


def test_a_report_that_renames_something_never_warns(chain):
    """The layout's own report renames four nets, and a copy with two rows
    unapplied renames the other two. Both did what the flag asks, so neither
    gets the zero-rename warning -- unapplied rows alone are not a no-op."""
    original = _extract_with_report(chain, "plain", str(chain["root"] / "some.spice"))
    variant = _report_variant(chain, _unapply_two_rows)
    mixed = run_extract(
        chain["layouts"]["plain"],
        "sky130",
        output=str(chain["root"] / "some-mixed.spice"),
        lvs_report=variant,
    )
    original_block = original["net_names_from_lvs"]
    assert original_block["renamed_count"] == len(_REFERENCE_NODES)
    # The spellings are KLayout's, so read them off the original report's own
    # sample rather than hard-coding them.
    spellings = {
        entry["to"]: entry["from"] for entry in original_block["renamed_sample"]
    }
    assert sorted(spellings) == sorted(_REFERENCE_NODES)
    # The sample is sorted by `from` (a string: `\$10` sorts before `\$8`).
    applied = sorted(
        ({"from": spellings[node], "to": node} for node in ("N3", "N4")),
        key=lambda entry: entry["from"],
    )
    assert mixed["net_names_from_lvs"] == {
        "renamed_count": 2,
        "renamed_sample": applied,
        "unapplied": {"no_reference": 1, "heuristic": 1, "other_circuit": 0},
        "report_sha256": sha256_file(variant),
    }
    names = {net["name"] for net in mixed["nets"]}
    # N3/N4 renamed; N1/N2 keep the anonymous spellings they were paired with.
    assert {"N3", "N4"} <= names
    assert {spellings["N1"], spellings["N2"]} <= names
    assert not {"N1", "N2"} & names
    for report in (original, mixed):
        assert not any(
            warning.startswith(_ZERO_RENAME_WARNING) for warning in report["warnings"]
        )


def test_request_document_form_resolves_the_report_path(chain, tmp_path):
    """The document form carries the same flag as ``net_names_from_lvs``,
    its path resolved against the document's own directory like every other
    input file."""
    (tmp_path / "lvs.json").write_text(Path(chain["lvs"]["plain"]).read_text())
    request = tmp_path / "extract.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": chain["layouts"]["plain"],
                "deck": "sky130",
                "output": str(tmp_path / "out.spice"),
                "net_names_from_lvs": "lvs.json",
            }
        )
    )
    assert main(["extract", str(request), "--format", "json"]) == 0
    written = (tmp_path / "out.spice").read_text()
    assert "\\$" not in written
    assert all(re.search(rf"\b{node}\b", written) for node in _REFERENCE_NODES)


def test_a_report_for_another_layout_is_refused_before_anything_is_written(
    chain, capsys
):
    """The stale-input case: the rotated layout extracted with the plain
    layout's report fails with a documented ``code`` (exit 1), names the net
    it could not find, and writes no netlist."""
    output = chain["root"] / "stale.spice"
    assert (
        main(
            [
                "extract",
                chain["layouts"]["rotated"],
                "--deck",
                "sky130",
                "-o",
                str(output),
                "--net-names-from-lvs",
                chain["lvs"]["plain"],
                "--format",
                "json",
            ]
        )
    ) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "lvs_report_net_unknown"
    assert "no net was renamed" in error["message"]
    assert re.search(r"'\\\\\$[0-9]+'", error["message"]), error["message"]
    assert not output.exists()


# --------------------------------------------------------------------------- #
# Same-named sibling nets, resolved by layout_structural_id (issue #9342)
# --------------------------------------------------------------------------- #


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

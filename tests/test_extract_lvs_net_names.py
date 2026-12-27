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
``tests/test_extract_lvs_net_names_unit.py``, and the same-named-sibling case
(#9342) is end-to-end in ``tests/test_extract_lvs_net_names_siblings.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.extract_lvs_net_names_fixtures import (
    _REFERENCE_NODES,
    chain_outputs,
    device_cards,
    lvs_report,
    make_chain,
    reference_netlist,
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
    # The emitted report's `netlist_path` is a `{path, scope}` envelope since
    # schema 6 (issue #9595); the netlist is the `-o` passed above.
    assert device_cards(str(chain["root"] / "zero.spice")) == device_cards(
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


@pytest.mark.parametrize("status", ["match", "mismatch"])
def test_a_compacted_report_is_refused_naming_the_omission(chain, capsys, status):
    """Issue #11147: a report produced with ``klt lvs
    --omit-net-correspondence`` has ``net_correspondence: []`` because the
    rows were dropped. It is refused by the report's own echo (exit 1,
    ``lvs_report_unreadable``, the message naming the omission), never
    applied as a valid report that happens to rename nothing. The omission is
    checked before ``status``, so a compacted non-matching report is refused
    the same way, not as ``lvs_report_not_matched``."""

    def _compacted(document) -> None:
        document["status"] = status
        document["net_correspondence_count"] = len(document["net_correspondence"])
        document["net_correspondence"] = []
        document["net_correspondence_omitted"] = True

    output = chain["root"] / "compacted.spice"
    assert (
        main(
            [
                "extract",
                chain["layouts"]["plain"],
                "--deck",
                "sky130",
                "-o",
                str(output),
                "--net-names-from-lvs",
                _report_variant(chain, _compacted),
                "--format",
                "json",
            ]
        )
    ) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "lvs_report_unreadable"
    assert "--omit-net-correspondence" in error["message"]
    assert re.search(r"\d+ rows omitted", error["message"]), error["message"]
    assert not output.exists()

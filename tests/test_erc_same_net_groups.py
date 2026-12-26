"""``same_net_groups`` reports the islands of a ``same_net_as`` group (issue #11204).

``nets[].matched_islands`` counts the islands carrying one label and
``erc.expected_short_missing`` reports a tied pair that shares none, so a
two-island group and a three-island group read alike -- and a split group
can be ``clean``, each pair satisfied by sharing any one island. The report
now states each group's island count and membership directly. Split out of
``tests/test_erc.py`` to respect the per-file size ratchet; the labelled
``li1`` bar fixture it already exercises ``same_net_as`` with is imported
from there.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.erc_substrate_fixtures import _ptie, _run, _spec, _two_rails
from klayout_tools.cli import main
from klayout_tools.erc import rerun_erc_report, run_erc
from test_erc import (
    _nets_fixture_layout,
    _nets_spec,
    _same_net_as_report,
    _um,
    _write_spec,
)

VSS = {"name": "VSS", "kind": "supply"}
TIED = ({"name": "A", "kind": "supply", "same_net_as": "VSS"},)
_GUARD = {"name": "B", "kind": "supply", "same_net_as": "VSS"}


def test_a_drawn_tie_is_one_island_carrying_every_member(tmp_path):
    report = _same_net_as_report(
        tmp_path,
        "drawn",
        nets=[VSS, {"name": "VSS_SUB", "kind": "supply", "same_net_as": "VSS"}],
        bars=[(10, 12, ["VSS", "VSS_SUB"])],
    )

    assert report["same_net_groups"] == [
        {
            "members": ["VSS", "VSS_SUB"],
            "island_count": 1,
            "islands": [["VSS", "VSS_SUB"]],
        }
    ]
    assert list(report).index("same_net_groups") == list(report).index("nets") + 1


@pytest.mark.parametrize(
    ("bars", "declared", "matched", "islands", "erc_status"),
    [
        (
            [(10, 11, ["VSS"]), (15, 17, ["A", "B"])],
            {},
            [1, 1, 1],
            [["A", "B"], ["VSS"]],
            "violations",
        ),
        (
            [(10, 11, ["VSS"]), (15, 16, ["A"]), (20, 21, ["B"])],
            {},
            [1, 1, 1],
            [["A"], ["B"], ["VSS"]],
            "violations",
        ),
        (
            [(10, 12, ["VSS", "B"]), (15, 17, ["VSS", "A"])],
            {"islands": 2},
            [2, 1, 1],
            [["VSS", "A"], ["VSS", "B"]],
            "clean",
        ),
    ],
    ids=["two-islands", "three-islands", "clean-but-split"],
)
def test_the_group_states_its_islands_whatever_the_findings_say(
    tmp_path, bars, declared, matched, islands, erc_status
):
    """The curator's three layouts. The first two report identical findings
    and identical ``matched_islands``; only the group's count tells the 2
    from the 3. The third is ``clean`` while split, its shared islands each
    counted once."""
    report = _same_net_as_report(
        tmp_path, "table", nets=[{**VSS, **declared}, *TIED, _GUARD], bars=bars
    )

    assert report["erc_status"] == erc_status
    assert [(f["rule"], f["net"], f["other_net"]) for f in report["erc_findings"]] == (
        []
        if erc_status == "clean"
        else [
            ("erc.expected_short_missing", "A", "VSS"),
            ("erc.expected_short_missing", "B", "VSS"),
        ]
    )
    assert [n["matched_islands"] for n in report["nets"]] == matched
    (group,) = report["same_net_groups"]
    assert group["members"] == ["VSS", "A", "B"]
    assert group["island_count"] == len(islands)
    assert group["islands"] == islands


def test_a_cut_chain_names_which_members_are_still_joined(tmp_path):
    """One finding for a three-member chain leaves the third name's side
    unstated; the group's islands say it."""
    nets = [VSS, *TIED, {"name": "B", "kind": "supply", "same_net_as": "A"}]
    drawn = _same_net_as_report(
        tmp_path, "chain", nets=nets, bars=[(10, 13, ["VSS", "A", "B"])]
    )
    assert drawn["same_net_groups"][0]["island_count"] == 1

    cut = _same_net_as_report(
        tmp_path, "chain_cut", nets=nets, bars=[(10, 11, ["VSS"]), (15, 17, ["A", "B"])]
    )
    assert [(f["rule"], f["net"], f["other_net"]) for f in cut["erc_findings"]] == [
        ("erc.expected_short_missing", "A", "VSS")
    ]
    assert cut["same_net_groups"] == [
        {
            "members": ["VSS", "A", "B"],
            "island_count": 2,
            "islands": [["A", "B"], ["VSS"]],
        }
    ]


def test_a_member_matching_no_geometry_is_kept_on_no_island(tmp_path):
    report = _same_net_as_report(
        tmp_path,
        "absent",
        nets=[VSS, {"name": "VSS_SUB", "kind": "supply", "same_net_as": "VSS"}],
        bars=[(10, 11, ["VSS"])],
    )

    assert report["same_net_groups"] == [
        {"members": ["VSS", "VSS_SUB"], "island_count": 1, "islands": [["VSS"]]}
    ]


@pytest.mark.parametrize(
    ("members", "labels", "islands"),
    [
        (["A", "B"], ["A,B"], []),
        (["A", "B"], ["A", "B"], [["A", "B"]]),
        (["A,B", "C"], ["A,B", "C"], [["A,B", "C"]]),
        (["A,B", "C"], ["A", "B", "C"], [["C"]]),
        (["VSS", "$1"], ["VSS"], [["VSS"]]),
        (["VSS", "$1"], ["VSS", "$1"], [["VSS", "$1"]]),
    ],
    ids=[
        "one-comma-text-is-neither-name",
        "two-texts-are-both-names",
        "drawn-comma-name",
        "absent-comma-name",
        "absent-dollar-name",
        "drawn-dollar-name",
    ],
)
def test_members_are_matched_against_each_islands_exact_label_text(
    tmp_path, members, labels, islands
):
    """``Net.expanded_name()`` comma-joins an island's labels and generates
    ``$1`` for the fixture's unlabelled gate island; neither is a drawn
    label, so neither may put a member on an island."""
    first, second = members
    report = _same_net_as_report(
        tmp_path,
        "exact",
        nets=[
            {"name": first, "kind": "supply"},
            {"name": second, "kind": "supply", "same_net_as": first},
        ],
        bars=[(10, 14, labels)],
    )

    assert report["same_net_groups"] == [
        {"members": members, "island_count": len(islands), "islands": islands}
    ]


def test_labels_of_one_island_are_read_from_every_stackup_label_layer(tmp_path):
    layout, top, _, _, label = _nets_fixture_layout()
    licon = layout.layer(2, 0)
    top.shapes(licon).insert(kdb.Box.new(_um(0.2), _um(0.2), _um(0.4), _um(0.4)))
    top.shapes(label).insert(kdb.Text("VSS", kdb.Trans(_um(0.5), _um(0.5))))
    top.shapes(layout.layer(1, 5)).insert(kdb.Text("A", kdb.Trans(_um(0.7), _um(0.7))))
    gds = tmp_path / "two_layers.gds"
    layout.write(str(gds))
    spec = _nets_spec(nets=[VSS, *TIED])
    spec["stackup"][0]["label_layer"] = "1/5"
    spec["vias"] = [{"name": "licon", "layer": "2/0", "between": ["poly", "li1"]}]
    _write_spec(tmp_path / "two_layers.erc.json", spec)

    report = run_erc(str(gds), str(tmp_path / "two_layers.erc.json"))

    assert report["same_net_groups"] == [
        {"members": ["VSS", "A"], "island_count": 1, "islands": [["VSS", "A"]]}
    ]


def test_each_group_is_its_own_entry_in_spec_order(tmp_path):
    report = _same_net_as_report(
        tmp_path,
        "two_groups",
        nets=[
            VSS,
            {"name": "VSS_SUB", "kind": "supply", "same_net_as": "VSS"},
            {"name": "VDD", "kind": "supply"},
            {"name": "VDD_SUB", "kind": "supply", "same_net_as": "VDD"},
        ],
        bars=[(10, 12, ["VSS", "VSS_SUB"]), (15, 16, ["VDD"]), (20, 21, ["VDD_SUB"])],
    )

    assert report["same_net_groups"] == [
        {
            "members": ["VSS", "VSS_SUB"],
            "island_count": 1,
            "islands": [["VSS", "VSS_SUB"]],
        },
        {
            "members": ["VDD", "VDD_SUB"],
            "island_count": 2,
            "islands": [["VDD"], ["VDD_SUB"]],
        },
    ]


@pytest.mark.parametrize("nets", [[VSS, {"name": "VDD", "kind": "supply"}], []])
def test_no_declared_tie_is_an_empty_list(tmp_path, nets):
    report = _same_net_as_report(
        tmp_path, "none", nets=nets, bars=[(10, 11, ["VSS"]), (15, 16, ["VDD"])]
    )

    assert report["same_net_groups"] == []


def test_a_pair_joined_only_through_the_substrate_is_two_islands_in_metal(tmp_path):
    """The count is over the drawn-conductor graph, the basis of
    ``nets[].matched_islands``: the substrate pass clears the finding and
    leaves the count alone."""
    layout, _ = _two_rails()
    spec = _spec([_ptie("p1", "VSS"), _ptie("p2", "VSS2")], nets=())
    spec["nets"] = [
        {"name": "VSS", "kind": "supply"},
        {"name": "VSS2", "kind": "supply", "same_net_as": "VSS"},
    ]
    report = _run(tmp_path, layout, spec)

    assert report["provenance"]["substrate_declared_joins"] == [
        {"net": "VSS", "other_net": "VSS2", "via": "substrate"}
    ]
    assert not [
        f for f in report["erc_findings"] if f["rule"] == "erc.expected_short_missing"
    ]
    assert report["same_net_groups"] == [
        {"members": ["VSS", "VSS2"], "island_count": 2, "islands": [["VSS"], ["VSS2"]]}
    ]


def test_rerun_of_a_report_predating_the_field_still_matches(tmp_path):
    (tmp_path / ".git").mkdir()
    report = _same_net_as_report(
        tmp_path,
        "rerun",
        nets=[VSS, *TIED, _GUARD],
        bars=[(10, 11, ["VSS"]), (15, 17, ["A", "B"])],
    )
    saved = tmp_path / "report.json"
    earlier = {k: v for k, v in report.items() if k != "same_net_groups"}
    saved.write_text(json.dumps(earlier))
    result = rerun_erc_report(str(saved))
    assert result["status"] == "match" and result["drift"] == []
    assert result["fresh"]["same_net_groups"][0]["island_count"] == 2

    tampered = json.loads(json.dumps(report))
    tampered["same_net_groups"][0]["island_count"] = 1
    saved.write_text(json.dumps(tampered))
    drift = rerun_erc_report(str(saved))["drift"]
    assert [d["field"] for d in drift] == ["same_net_groups.0.island_count"]


def test_text_names_each_groups_island_count(tmp_path, capsys):
    _same_net_as_report(
        tmp_path,
        "text",
        nets=[VSS, *TIED, _GUARD],
        bars=[(10, 11, ["VSS"]), (15, 17, ["A", "B"])],
    )
    _same_net_as_report(
        tmp_path,
        "text_drawn",
        nets=[VSS, {"name": "VSS_SUB", "kind": "supply", "same_net_as": "VSS"}],
        bars=[(10, 12, ["VSS", "VSS_SUB"])],
    )
    _same_net_as_report(tmp_path, "text_none", nets=[VSS], bars=[(10, 11, ["VSS"])])

    main(["erc", str(tmp_path / "text.gds"), str(tmp_path / "text.erc.json")])
    split = capsys.readouterr().out
    main(
        ["erc", str(tmp_path / "text_drawn.gds"), str(tmp_path / "text_drawn.erc.json")]
    )
    drawn = capsys.readouterr().out
    main(["erc", str(tmp_path / "text_none.gds"), str(tmp_path / "text_none.erc.json")])
    none = capsys.readouterr().out

    assert (
        'same_net_groups: 1\n  ["VSS", "A", "B"]: island_count=2\n'
        '    island 1: ["A", "B"]\n    island 2: ["VSS"]\n'
    ) in split
    assert 'same_net_groups: 1\n  ["VSS", "VSS_SUB"]: island_count=1\n' in drawn
    assert "island 1:" not in drawn
    assert "same_net_groups" not in none


@pytest.mark.parametrize(
    ("bars", "island_lines"),
    [
        ([(10, 13, ["A,B"])], ['    island 1: ["A,B"]']),
        ([(10, 13, ["A", "B"])], ['    island 1: ["A", "B"]']),
        (
            [(10, 13, ["A,B"]), (15, 18, ["A", "B"])],
            ['    island 1: ["A", "B"]', '    island 2: ["A,B"]'],
        ),
    ],
    ids=["one-comma-label", "two-labels", "both-islands"],
)
def test_text_distinguishes_comma_labels_from_separate_labels(
    tmp_path, capsys, bars, island_lines
):
    _same_net_as_report(
        tmp_path,
        "comma",
        nets=[
            {"name": "A", "kind": "supply"},
            {"name": "B", "kind": "supply", "same_net_as": "A"},
            {"name": "A,B", "kind": "supply", "same_net_as": "A"},
        ],
        bars=bars,
    )

    main(["erc", str(tmp_path / "comma.gds"), str(tmp_path / "comma.erc.json")])
    output = capsys.readouterr().out

    expected = [
        "same_net_groups: 1",
        f'  ["A", "B", "A,B"]: island_count={len(island_lines)}',
        *island_lines,
    ]
    assert "\n".join(expected) + "\n" in output

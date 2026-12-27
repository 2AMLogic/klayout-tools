"""A foundry-cell exception for a cell the block places more than once: the
record's ``instances`` (issue #11091), beside the N-identical-records form.
"""

import json

import klayout.db as kdb
import pytest

from klayout_tools._provenance import cell_geometry_digest, sha256_file
from klayout_tools.cli import main
from klayout_tools.cli.signoff_cmd import _print_foundry_cell_exceptions
from klayout_tools.signoff import build_tier_report

RULES = {"met4.2": 3, "met5.1": 2}
CITED = ("cell", "cell_hash", "rules", "bare_cell_report")
HASH = "sha256:" + "b" * 64


def _pad(layout):
    layout.dbu = 0.001
    pad = layout.create_cell("PAD")
    pad.shapes(layout.layer(71, 20)).insert(kdb.Box(0, 0, 1000, 1000))
    return pad


def _drc(layout, rule_counts, **extra):
    return {
        "schema_version": 1,
        "file": layout,
        "deck": "sky130",
        "status": "violations",
        "violation_count": sum(rule_counts.values()),
        "rule_counts": rule_counts,
        "violations": [],
        "metrics": {"drc__error__count": sum(rule_counts.values())},
        "provenance": {"input": {"content_hash": f"sha256:{sha256_file(layout)}"}},
        **extra,
    }


def _placed(tmp_path, place, *, placements, **report_fields):
    """A block whose TOP places PAD as ``place`` does, a DRC report counting
    every placement, and a bare-cell record whose ``rules`` are cell-alone."""
    bare = kdb.Layout()
    _pad(bare)
    bare_path = str(tmp_path / "bare.gds")
    bare.write(bare_path)
    block = kdb.Layout()
    pad = _pad(block)
    place(block, block.create_cell("TOP"), pad)
    block_path = str(tmp_path / "block.gds")
    block.write(block_path)
    report = tmp_path / "block-drc.json"
    report.write_text(
        json.dumps(
            _drc(
                block_path,
                {rule: n * placements for rule, n in RULES.items()},
                **report_fields,
            )
        )
    )
    bare_report = tmp_path / "bare-drc.json"
    bare_report.write_text(json.dumps(_drc(bare_path, RULES)))
    return report, {
        "cell": "PAD",
        "cell_hash": cell_geometry_digest(bare_path, "PAD"),
        "rules": RULES,
        "bare_cell_layout": bare_path,
        "bare_cell_report": str(bare_report),
    }


def _item3(report, exceptions):
    manifest = {
        "block": "b",
        "kind": "analog",
        "evidence": {"3": {"file": str(report), "foundry_cell_exceptions": exceptions}},
    }
    return next(i for i in build_tier_report(manifest)["items"] if i["id"] == 3)


def _lapsed(report, *records):
    item = _item3(report, list(records))
    assert item["status"] == "unmet", item
    return item["detail"]["foundry_cell_exceptions"]["lapsed"]


def _direct(count):
    def place(layout, top, pad):
        for index in range(count):
            top.insert(kdb.CellInstArray(pad.cell_index(), kdb.Trans(index * 2000, 0)))

    return place


def _array(count):
    def place(layout, top, pad):
        top.insert(
            kdb.CellInstArray(
                pad.cell_index(),
                kdb.Trans(),
                kdb.Vector(2000, 0),
                kdb.Vector(0, 2000),
                count,
                1,
            )
        )

    return place


def _nested(wrappers, per_wrapper):
    def place(layout, top, pad):
        wrap = layout.create_cell("WRAP")
        _array(per_wrapper)(layout, wrap, pad)
        top.insert(
            kdb.CellInstArray(
                wrap.cell_index(),
                kdb.Trans(),
                kdb.Vector(0, 5000),
                kdb.Vector(5000, 0),
                wrappers,
                1,
            )
        )

    return place


def _with_sibling_top(place):
    def build(layout, top, pad):
        place(layout, top, pad)
        other = layout.create_cell("OTHER")
        other.insert(kdb.CellInstArray(pad.cell_index(), kdb.Trans()))

    return build


@pytest.mark.parametrize(
    ("place", "placements"),
    [(_direct(2), 2), (_array(4), 4), (_nested(3, 2), 6)],
    ids=["direct", "array", "nested"],
)
def test_one_record_with_instances_covers_every_placement(tmp_path, place, placements):
    report, exc = _placed(tmp_path, place, placements=placements)
    item = _item3(report, [{**exc, "instances": placements}])
    assert item["status"] == "met", item
    assert item["citation"]["foundry_cell_exceptions"] == [
        {**{k: exc[k] for k in CITED}, "instances": placements}
    ]


def test_two_identical_records_still_met_and_cited_as_before(tmp_path):
    report, exc = _placed(tmp_path, _direct(2), placements=2)
    item = _item3(report, [exc, dict(exc)])
    assert item["status"] == "met"
    assert (
        item["citation"]["foundry_cell_exceptions"] == [{k: exc[k] for k in CITED}] * 2
    )


def test_wrong_instances_is_unmet_with_its_own_token(tmp_path):
    report, exc = _placed(tmp_path, _direct(2), placements=2)
    item = _item3(report, [{**exc, "instances": 3}])
    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    assert item["detail"]["foundry_cell_exceptions"] == {
        "applied": False,
        "lapsed": ["block_counts_differ", "instance_count_mismatch"],
    }


def test_instances_right_but_block_counts_differ_still_lapses(tmp_path):
    """``instances`` widens the coverage sum; it does not replace the count
    check. A report carrying an extra violation of an excepted rule still
    lapses, and only on that count."""
    report, exc = _placed(tmp_path, _direct(2), placements=2)
    data = json.loads(report.read_text())
    data["rule_counts"]["met5.1"] += 1
    data["violation_count"] += 1
    data["metrics"]["drc__error__count"] += 1
    report.write_text(json.dumps(data))
    assert _lapsed(report, {**exc, "instances": 2}) == ["block_counts_differ"]


@pytest.mark.parametrize(
    "records",
    [({"instances": 1}, {"instances": 2}), ({"instances": 2}, {})],
    ids=["pooled-declared", "declared-beside-undeclared"],
)
def test_repeated_records_are_never_pooled_against_the_layout(tmp_path, records):
    """Each record is compared with the layout on its own. Records whose
    ``instances`` sum to the placement count still lapse when none of them
    states it, though the block's counts then match exactly."""
    report, exc = _placed(tmp_path, _direct(3), placements=3)
    assert _lapsed(report, *({**exc, **fields} for fields in records)) == [
        "instance_count_mismatch"
    ]


def test_truthful_repeated_instances_records_lapse_on_the_count_sum(tmp_path):
    report, exc = _placed(tmp_path, _direct(2), placements=2)
    assert _lapsed(report, {**exc, "instances": 2}, {**exc, "instances": 2}) == [
        "block_counts_differ"
    ]


def test_instances_count_only_under_the_report_top(tmp_path):
    """A ``klt drc --top`` report's violations are that cell's subtree alone,
    so a sibling top's placement is not one of them."""
    report, exc = _placed(
        tmp_path, _with_sibling_top(_direct(2)), placements=2, top="TOP"
    )
    assert _item3(report, [{**exc, "instances": 2}])["status"] == "met"
    assert _lapsed(report, {**exc, "instances": 3}) == [
        "block_counts_differ",
        "instance_count_mismatch",
    ]


def test_instances_without_a_report_top_sum_every_top_cell(tmp_path):
    report, exc = _placed(tmp_path, _with_sibling_top(_direct(2)), placements=3)
    assert _item3(report, [{**exc, "instances": 3}])["status"] == "met"
    assert _lapsed(report, {**exc, "instances": 2}) == [
        "block_counts_differ",
        "instance_count_mismatch",
    ]


def test_instances_lapse_when_the_report_top_is_not_in_the_layout(tmp_path):
    report, exc = _placed(tmp_path, _direct(2), placements=2, top="ABSENT")
    assert _lapsed(report, {**exc, "instances": 2}) == ["instance_count_mismatch"]


def test_instances_lapse_when_the_block_layout_is_unreadable(tmp_path):
    report, exc = _placed(tmp_path, _direct(2), placements=2)
    (tmp_path / "block.gds").unlink()
    assert _lapsed(report, {**exc, "instances": 2}) == [
        "instance_count_mismatch",
        "layout_unreadable",
    ]


@pytest.mark.parametrize("value", [0, -1, 1.0, "2", True, False, None, [2]])
def test_malformed_instances_is_invalid_evidence(tmp_path, value):
    report, exc = _placed(tmp_path, _direct(2), placements=2)
    item = _item3(report, [{**exc, "instances": value}])
    assert item["status"] == "unmet"
    assert item["reason"] == "invalid_evidence"


def test_renderer_names_the_placement_count_beside_the_cell(capsys):
    """The rule counts shown stay cell-alone; ``xN`` is the placement count."""
    _print_foundry_cell_exceptions(
        {
            "foundry_cell_exceptions": [
                {"cell": "PAD", "cell_hash": HASH, "rules": RULES, "instances": 12}
            ]
        }
    )
    assert capsys.readouterr().out.splitlines() == [
        f"        foundry-cell exception: PAD x12 ({HASH}): met4.2=3, met5.1=2"
    ]


def test_renderer_without_instances_is_unchanged(capsys):
    _print_foundry_cell_exceptions(
        {
            "foundry_cell_exceptions": [
                {"cell": "PAD", "cell_hash": HASH, "rules": RULES}
            ]
        }
    )
    assert capsys.readouterr().out.splitlines() == [
        f"        foundry-cell exception: PAD ({HASH}): met4.2=3, met5.1=2"
    ]


def test_cli_text_names_the_placement_count(tmp_path, capsys):
    report, exc = _placed(tmp_path, _direct(4), placements=4)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "block": "b",
                "kind": "analog",
                "evidence": {
                    "3": {
                        "file": str(report),
                        "foundry_cell_exceptions": [{**exc, "instances": 4}],
                    }
                },
            }
        )
    )

    exit_code = main(["signoff", "--manifest", str(manifest_path), "--format", "text"])

    assert exit_code == 3  # item 3 is met; the rest of the T1 list is not
    line = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if "foundry-cell exception" in line
    )
    assert "PAD x4 (" in line

"""T1 item 3 disclosed foundry-cell DRC exceptions (issue #4530)."""

import json

import klayout.db as kdb
import pytest

from klayout_tools import signoff_foundry_cell as foundry_cell
from klayout_tools._provenance import cell_geometry_digest, sha256_file
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report

RULES = {"met4.2": 3, "met5.1": 2}


def _gds(path, *, pad_width=1000, with_top=False):
    layout = kdb.Layout()
    layout.dbu = 0.001
    layer = layout.layer(71, 20)
    pad = layout.create_cell("PAD")
    pad.shapes(layer).insert(kdb.Box(0, 0, pad_width, 1000))
    if with_top:
        top = layout.create_cell("TOP")
        top.insert(kdb.CellInstArray(pad.cell_index(), kdb.Trans()))
    layout.write(str(path))
    return str(path)


def _drc(layout, rule_counts, status="violations", **extra):
    return {
        "schema_version": 1,
        "file": layout,
        "deck": "sky130",
        "status": status,
        "violation_count": sum(rule_counts.values()),
        "rule_counts": rule_counts,
        "violations": [],
        "metrics": {"drc__error__count": sum(rule_counts.values())},
        "provenance": {
            "klt_version": "0.2.0",
            "klayout_version": "0.30.10",
            "pdk": None,
            "deck": {"name": "sky130", "content_hash": "sha256:deck"},
            "input": {"content_hash": f"sha256:{sha256_file(layout)}"},
        },
        **extra,
    }


def _setup(tmp_path, *, block_counts=None, bare_counts=None, rules=None):
    block = _gds(tmp_path / "block.gds", with_top=True)
    bare = _gds(tmp_path / "bare.gds")
    report = tmp_path / "block-drc.json"
    report.write_text(json.dumps(_drc(block, block_counts or RULES)))
    bare_report = tmp_path / "bare-drc.json"
    bare_report.write_text(json.dumps(_drc(bare, bare_counts or RULES)))
    exc = {
        "cell": "PAD",
        "cell_hash": cell_geometry_digest(bare, "PAD"),
        "rules": rules or RULES,
        "bare_cell_layout": bare,
        "bare_cell_report": str(bare_report),
    }
    return report, exc


def _item3(report, exceptions):
    manifest = {
        "block": "b",
        "kind": "analog",
        "evidence": {"3": {"file": str(report), "foundry_cell_exceptions": exceptions}},
    }
    return next(i for i in build_tier_report(manifest)["items"] if i["id"] == 3)


def test_cell_digest_is_hierarchy_independent(tmp_path):
    block = _gds(tmp_path / "a.gds", with_top=True)
    bare = _gds(tmp_path / "b.gds")
    assert cell_geometry_digest(block, "PAD") == cell_geometry_digest(bare, "PAD")
    assert cell_geometry_digest(block, "NOPE") is None


def test_valid_exception_is_met_and_listed(tmp_path):
    report, exc = _setup(tmp_path)
    item = _item3(report, [exc])
    assert item["status"] == "met", item
    listed = item["citation"]["foundry_cell_exceptions"]
    assert listed == [
        {
            "cell": "PAD",
            "cell_hash": exc["cell_hash"],
            "rules": RULES,
            "bare_cell_report": exc["bare_cell_report"],
        }
    ]


def test_without_exception_violations_stay_unmet(tmp_path):
    report, _ = _setup(tmp_path)
    manifest = {"block": "b", "kind": "analog", "evidence": {"3": str(report)}}
    item = next(i for i in build_tier_report(manifest)["items"] if i["id"] == 3)
    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"


def test_bare_cell_counts_differ_is_unmet(tmp_path):
    report, exc = _setup(tmp_path, bare_counts={"met4.2": 3, "met5.1": 1})
    item = _item3(report, [exc])
    assert item["status"] == "unmet"
    lapsed = item["detail"]["foundry_cell_exceptions"]["lapsed"]
    assert "bare_cell_counts_differ" in lapsed


def test_cell_hash_change_is_unmet(tmp_path):
    report, exc = _setup(tmp_path)
    _gds(tmp_path / "block.gds", pad_width=1200, with_top=True)  # cell edited
    # keep the report's input hash current so only the cell hash can lapse
    block_report = json.loads(report.read_text())
    block_report["provenance"]["input"]["content_hash"] = "sha256:" + sha256_file(
        str(tmp_path / "block.gds")
    )
    report.write_text(json.dumps(block_report))
    item = _item3(report, [exc])
    assert item["status"] == "unmet"
    assert "cell_hash_mismatch" in item["detail"]["foundry_cell_exceptions"]["lapsed"]


def test_violation_outside_excepted_cell_is_unmet(tmp_path):
    report, exc = _setup(tmp_path, block_counts={"met4.2": 3, "met5.1": 2, "m1.1": 1})
    item = _item3(report, [exc])
    assert item["status"] == "unmet"
    assert "block_counts_differ" in item["detail"]["foundry_cell_exceptions"]["lapsed"]


def test_violation_attributed_to_other_cell_is_unmet(tmp_path):
    report, exc = _setup(tmp_path)
    data = json.loads(report.read_text())
    data["violations"] = [{"rule": "met4.2", "source_cell": "MY_BLOCK"}]
    report.write_text(json.dumps(data))
    item = _item3(report, [exc])
    assert item["status"] == "unmet"
    assert (
        "violation_outside_excepted_cell"
        in item["detail"]["foundry_cell_exceptions"]["lapsed"]
    )


def _with_violations(tmp_path, violations, **fields):
    report, exc = _setup(tmp_path)
    data = json.loads(report.read_text())
    data["violations"] = violations
    data.update(fields)
    report.write_text(json.dumps(data))
    return _item3(report, [exc])


def test_violation_beneath_excepted_cell_is_met(tmp_path):
    item = _with_violations(
        tmp_path,
        [
            {"rule": "met4.2", "source_cell": "B", "source_path": ["PAD", "A", "B"]},
            {
                "rule": "met4.2",
                "source_cell": "B",
                "source_path": ["BLK", "PAD", "A", "B"],
            },
        ],
    )
    assert item["status"] == "met"


def test_source_path_without_excepted_cell_is_unmet(tmp_path):
    item = _with_violations(
        tmp_path,
        [{"rule": "met4.2", "source_cell": "X", "source_path": ["MY_BLOCK", "X"]}],
    )
    assert item["status"] == "unmet"
    assert (
        "violation_outside_excepted_cell"
        in item["detail"]["foundry_cell_exceptions"]["lapsed"]
    )


def test_klayout_engine_attribution_now_lapses_outside_cell(tmp_path):
    # Pin the native-deck grading change (issue #5661): the RDB `klayout`
    # engine used to always report `source_cell: null`, so an exception
    # applied on per-rule counts alone. Now that the engine attributes
    # markers, the same report with an attributed marker outside the
    # excepted cell lapses.
    (tmp_path / "null").mkdir()
    (tmp_path / "set").mkdir()
    ok = _with_violations(
        tmp_path / "null",
        [{"rule": "met4.2", "source_cell": None, "source_path": None}],
    )
    assert ok["status"] == "met"
    bad = _with_violations(
        tmp_path / "set",
        [{"rule": "met4.2", "source_cell": "ROUTER", "source_path": None}],
    )
    assert bad["status"] == "unmet"
    assert (
        "violation_outside_excepted_cell"
        in bad["detail"]["foundry_cell_exceptions"]["lapsed"]
    )


def test_truncated_report_lapses_even_when_visible_rows_are_inside_cell(tmp_path):
    item = _with_violations(
        tmp_path,
        [{"rule": "met4.2", "source_cell": "B", "source_path": ["PAD", "A", "B"]}],
        violations_truncated=True,
        violations_serialized=1,
    )
    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    assert item["detail"]["foundry_cell_exceptions"] == {
        "applied": False,
        "lapsed": ["violations_truncated"],
    }


def test_truncated_report_with_count_mismatch_reports_both_lapses_sorted(tmp_path):
    item = _with_violations(
        tmp_path,
        [{"rule": "met4.2", "source_cell": "B", "source_path": ["PAD", "A", "B"]}],
        violations_truncated=True,
        violations_serialized=1,
        rule_counts={"met4.2": 3, "met5.1": 2, "m1.1": 1},
    )
    assert item["status"] == "unmet"
    assert item["detail"]["foundry_cell_exceptions"]["lapsed"] == [
        "block_counts_differ",
        "violations_truncated",
    ]


def test_explicitly_uncapped_report_grades_visible_rows_as_before(tmp_path):
    item = _with_violations(
        tmp_path,
        [{"rule": "met4.2", "source_cell": "B", "source_path": ["PAD", "A", "B"]}],
        violations_truncated=False,
    )
    assert item["status"] == "met"


def test_null_source_path_falls_back_to_source_cell(tmp_path):
    (tmp_path / "ok").mkdir()
    (tmp_path / "bad").mkdir()
    ok = _with_violations(
        tmp_path / "ok",
        [{"rule": "met4.2", "source_cell": "PAD", "source_path": None}],
    )
    assert ok["status"] == "met"
    bad = _with_violations(
        tmp_path / "bad",
        [{"rule": "met4.2", "source_cell": "X", "source_path": None}],
    )
    assert bad["status"] == "unmet"


def test_malformed_source_path_lapses_without_crashing(tmp_path):
    item = _with_violations(
        tmp_path,
        [{"rule": "met4.2", "source_cell": "X", "source_path": "PAD"}],
    )
    assert item["status"] == "unmet"


def test_stale_bare_cell_report_is_unmet(tmp_path):
    report, exc = _setup(tmp_path)
    bare_report = json.loads(open(exc["bare_cell_report"]).read())
    bare_report["provenance"]["input"]["content_hash"] = "sha256:stale"
    open(exc["bare_cell_report"], "w").write(json.dumps(bare_report))
    item = _item3(report, [exc])
    assert item["status"] == "unmet"
    assert (
        "bare_cell_report_stale" in item["detail"]["foundry_cell_exceptions"]["lapsed"]
    )


def _set_path(record, path, value):
    """Assign ``value`` at the dotted ``path`` inside the nested ``record``."""
    *parents, leaf = path.split(".")
    node = record
    for key in parents:
        node = node[key]
    node[leaf] = value


def _with_bare_report(tmp_path, path, value):
    report, exc = _setup(tmp_path)
    bare_report = json.loads(open(exc["bare_cell_report"]).read())
    _set_path(bare_report, path, value)
    open(exc["bare_cell_report"], "w").write(json.dumps(bare_report))
    return report, exc


MALFORMED_PROVENANCE = [
    ("provenance", "str"),
    ("provenance", [1]),
    ("provenance", 5),
    ("provenance.input", "x"),
    ("provenance.input", [{"content_hash": "sha256:x"}]),
    ("provenance.input.content_hash", 5),
    ("provenance.input.content_hash", ["sha256:x"]),
]


@pytest.mark.parametrize(("path", "value"), MALFORMED_PROVENANCE)
def test_malformed_bare_report_provenance_lapses_unreadable(tmp_path, path, value):
    """Issue #9569: a truthy non-object `provenance` / `provenance.input`, or
    a non-string `content_hash`, is a report that cannot be read -- it
    lapses instead of raising."""
    report, exc = _with_bare_report(tmp_path, path, value)
    assert foundry_cell.evaluate(json.loads(report.read_text()), [exc]) == (
        None,
        {"applied": False, "lapsed": ["bare_cell_report_unreadable"]},
    )
    item = _item3(report, [exc])
    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    assert item["detail"]["foundry_cell_exceptions"] == {
        "applied": False,
        "lapsed": ["bare_cell_report_unreadable"],
    }


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("provenance", ""),
        ("provenance", None),
        ("provenance.input", ""),
        ("provenance.input", None),
        ("provenance.input.content_hash", ""),
        ("provenance.input.content_hash", None),
    ],
)
def test_empty_provenance_block_lapses_stale_as_before(tmp_path, path, value):
    """An empty block is absorbed as absent, as before the #9569 guard: the
    report is stale, never unreadable."""
    report, exc = _with_bare_report(tmp_path, path, value)
    lapsed = _item3(report, [exc])["detail"]["foundry_cell_exceptions"]["lapsed"]
    assert "bare_cell_report_stale" in lapsed
    assert "bare_cell_report_unreadable" not in lapsed


def test_cli_manifest_reports_structured_lapse_for_malformed_bare_report(
    tmp_path, capsys
):
    """Issue #9569: `klt signoff --manifest` grades the lapse (exit 3, a
    report on stdout) instead of dying on a traceback with exit 1."""
    report, exc = _with_bare_report(tmp_path, "provenance", "str")
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "block": "b",
                "kind": "analog",
                "evidence": {
                    "3": {"file": str(report), "foundry_cell_exceptions": [exc]}
                },
            }
        )
    )

    exit_code = main(["signoff", "--manifest", str(manifest_path), "--format", "json"])

    assert exit_code == 3
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    result = json.loads(captured.out)
    item = next(i for i in result["items"] if i["id"] == 3)
    assert item["status"] == "unmet"
    assert item["detail"]["foundry_cell_exceptions"]["lapsed"] == [
        "bare_cell_report_unreadable"
    ]


def test_clean_report_ignores_exceptions(tmp_path):
    report, exc = _setup(tmp_path)
    report.write_text(json.dumps(_drc(str(tmp_path / "block.gds"), {}, status="clean")))
    assert _item3(report, [exc])["status"] == "met"
    assert "foundry_cell_exceptions" not in _item3(report, [exc])["citation"]


def test_malformed_exception_is_invalid_evidence(tmp_path):
    report, exc = _setup(tmp_path)
    del exc["cell_hash"]
    item = _item3(report, [exc])
    assert item["status"] == "unmet"
    assert item["reason"] == "invalid_evidence"

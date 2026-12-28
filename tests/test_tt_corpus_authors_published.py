"""The published `tt_sky130_authors.json` agrees with the files it joins (#8181)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from tt_corpus_authors_support import difference

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests/corpus"


def test_published_file_is_self_consistent():
    doc = json.loads((CORPUS / "tt_sky130_authors.json").read_text())
    baseline = json.loads((CORPUS / "tt_sky130_baseline.json").read_text())
    netlists = json.loads((CORPUS / "tt_sky130_optimized.json").read_text())
    credit = {
        row["macro"]: row
        for row in json.loads((CORPUS / "tt06_sky130_attribution.json").read_text())[
            "designs"
        ]
    }
    klt_rows = {(row["repo"], row["commit"]): row for row in baseline["designs"]}
    digests = {
        (row["repo"], row["commit"]): row.get("baseline_sha256")
        for row in netlists["designs"]
    }
    rows = doc["designs"]
    measured = sum("difference" in row for row in rows)
    assert (doc["total"], doc["measured"], doc["excluded"]) == (
        len(rows),
        measured,
        len(rows) - measured,
    )
    assert doc["filtered_joined"] == sum(
        "filtered" in row.get("difference", {}) for row in rows
    )
    assert (doc["shuttle"], doc["schema_version"], doc["stage"]) == (
        baseline["shuttle"],
        1,
        "synthesis",
    )
    assert doc["klt_pins"] == baseline["pins"]
    assert doc["liberty"] == baseline["pins"]["deck"]
    assert doc["source"]["commit"] in doc["source"]["license"]["url"]
    for row in rows:
        assert (row["repo"], row["commit"]) == (
            credit[row["macro"]]["repo"],
            credit[row["macro"]]["commit"],
        )
        assert (row["title"], row["author"]) == (
            credit[row["macro"]]["title"],
            credit[row["macro"]]["author"],
        )
        if "difference" not in row:
            assert row["exclusion"] and row["exclusion_reason"]
            continue
        assert row["license"] == klt_rows[row["repo"], row["commit"]]["license"]
        artifact = row["authors"]["artifact"]
        assert artifact["stage"] == doc["stage"]
        assert f"/{doc['source']['commit']}/{artifact['path']}" in artifact["url"]
        assert len(artifact["sha256"]) == 64
        commit_id = row["authors"]["flow"]["commit_id"]
        assert f"/{doc['source']['commit']}/{commit_id['path']}" in commit_id["url"]
        for source in (row["authors"], row["klt"]):
            histogram = source["cells_by_type"]
            assert sum(histogram.values()) == source["cells"]
            entries = source["excluded_for_comparability"].values()
            assert source["filtered"]["cells"] == source["cells"] - sum(
                entry["count"] for entry in entries
            )
            assert Decimal(str(source["filtered"]["area_um2"])) == Decimal(
                str(source["area_um2"])
            ) - sum((Decimal(str(entry["area_um2"])) for entry in entries), Decimal(0))
        klt = klt_rows[row["repo"], row["commit"]]
        assert (row["klt"]["cells"], row["klt"]["area_um2"]) == (
            klt["instance_count"],
            klt["area_um2"],
        )
        assert row["klt"]["netlist_sha256"] == digests[row["repo"], row["commit"]]
        assert row["difference"]["raw"] == difference(row["klt"], row["authors"])
        if "filtered" in row["difference"]:
            assert row["difference"]["filtered"] == difference(
                row["klt"]["filtered"], row["authors"]["filtered"]
            )

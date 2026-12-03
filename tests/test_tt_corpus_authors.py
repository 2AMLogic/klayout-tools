"""Offline tests for `scripts/tt_corpus_authors.py` (#8181): no network, no klt."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from test_tt_corpus_baseline import LICENSE, PROJECTS
from tt_corpus_authors_support import (
    APACHE,
    AREAS,
    AUTHORS,
    DECK,
    HOST,
    KLT,
    PINNED,
    RAW,
    SHUTTLE_COMMIT,
    Fixture,
    artifact,
    commit_id,
    difference,
    excluded,
    klt_row,
    netlist,
    priced,
    routes,
    sha256,
    stats,
)


@pytest.mark.parametrize("host", [HOST, PINNED], ids=["other-build", "pinned-build"])
def test_join_raw_and_filtered_with_provenance(tmp_path, monkeypatch, host):
    fixture = Fixture(tmp_path, monkeypatch, routes(), host=host)
    doc = fixture.execute()
    assert (doc["total"], doc["measured"], doc["filtered_joined"], doc["excluded"]) == (
        4,
        4,
        4,
        0,
    )
    assert doc["schema_version"] == 1
    assert doc["shuttle"] == "tt06"
    assert doc["stage"] == "synthesis"
    assert doc["source"] == {
        "repository": "https://github.com/TinyTapeout/tinytapeout-06",
        "commit": SHUTTLE_COMMIT,
        "license": {
            "file": "LICENSE",
            "spdx": "Apache-2.0",
            "url": RAW + "LICENSE",
            "sha256": sha256(APACHE),
        },
    }
    assert doc["liberty"] == {
        "name": DECK,
        "content_hash": "sha256:" + sha256(fixture.lib.read_bytes()),
    }
    assert doc["klt_pins"]["yosys"] == PINNED
    assert doc["comparability_filter"] == {
        "library": "sky130_fd_sc_hd",
        "excluded_patterns": [
            r"buf_\d+",
            r"conb_\d+",
            r"tap.*",
            r"fill.*",
            r"decap.*",
            r"diode.*",
        ],
    }
    assert sorted(fixture.remapped) == sorted(p["macro"] for p in PROJECTS)
    rows = {row["macro"]: row for row in doc["designs"]}
    assert list(rows) == [p["macro"] for p in PROJECTS]
    for project in PROJECTS:
        row = rows[project["macro"]]
        assert (row["repo"], row["commit"]) == (project["repo"], project["commit"])
        assert (row["title"], row["author"], row["license"]) == (
            f"title {project['macro']}",
            "An Author",
            LICENSE,
        )
        histogram = AUTHORS[project["macro"]]
        side = row["authors"]
        path = f"projects/{project['macro']}/stats/synthesis-stats.txt"
        assert side["artifact"] == {
            "stage": "synthesis",
            "path": path,
            "url": RAW + path,
            "sha256": sha256(stats(project["macro"], histogram)),
        }
        assert side["flow"] == {
            "commit_id": {
                "path": f"projects/{project['macro']}/commit_id.json",
                "url": RAW + f"projects/{project['macro']}/commit_id.json",
                "sha256": sha256(commit_id(project["commit"])),
            },
            "openlane_version": "OpenLane eaba5192c45aa333ab45216ce1773d75d539e9b3",
            "pdk_version": "open_pdks cd1748bb197f9b7af62a54507de6624e30363943",
        }
        assert side["cells"] == sum(histogram.values())
        assert side["area_um2"] == float(priced(histogram))
        assert side["cells_by_type"] == dict(sorted(histogram.items()))
        kept = {n: c for n, c in histogram.items() if n not in excluded(histogram)}
        assert side["excluded_for_comparability"] == {
            n: {"count": c, "area_um2": float(c * Decimal(AREAS[n]))}
            for n, c in sorted(excluded(histogram).items())
        }
        assert side["filtered"] == {
            "cells": sum(kept.values()),
            "area_um2": float(priced(kept)),
        }
        klt_histogram = KLT[project["macro"]]
        klt = row["klt"]
        assert klt["cells"] == sum(klt_histogram.values())
        assert klt["area_um2"] == float(priced(klt_histogram))
        assert klt["netlist_sha256"] == sha256(netlist(project["macro"], PINNED))
        assert klt["cells_by_type"] == dict(sorted(klt_histogram.items()))
        klt_kept = {
            n: c for n, c in klt_histogram.items() if n not in excluded(klt_histogram)
        }
        assert set(klt["excluded_for_comparability"]) == set(excluded(klt_histogram))
        assert klt["filtered"] == {
            "cells": sum(klt_kept.values()),
            "area_um2": float(priced(klt_kept)),
        }
        assert row["difference"] == {
            "raw": difference(klt, side),
            "filtered": difference(klt["filtered"], side["filtered"]),
        }
    lfsr = rows["tt_um_LFSR_shivam"]
    assert lfsr["authors"]["excluded_for_comparability"] == {
        "sky130_fd_sc_hd__buf_1": {"count": 9, "area_um2": 33.7824},
        "sky130_fd_sc_hd__buf_2": {"count": 8, "area_um2": 40.0384},
        "sky130_fd_sc_hd__conb_1": {"count": 16, "area_um2": 60.0576},
    }
    assert lfsr["difference"] == {
        "raw": {"area_um2": -55.0528, "area_pct": -40.0, "cells": -12},
        "filtered": {"area_um2": 18.768, "area_pct": 500.0, "cells": 5},
    }
    alu = rows["tt_um_ALU"]
    assert alu["authors"]["excluded_for_comparability"] == {
        "sky130_fd_sc_hd__buf_2": {"count": 1, "area_um2": 5.0048},
        "sky130_fd_sc_hd__conb_1": {"count": 18, "area_um2": 67.5648},
    }
    assert "sky130_fd_sc_hd__clkbuf_1" in alu["klt"]["cells_by_type"]
    assert alu["klt"]["excluded_for_comparability"] == {}
    pope = rows["tt_um_CKPope_top"]["authors"]["excluded_for_comparability"]
    assert list(pope) == [
        "sky130_fd_sc_hd__conb_1",
        "sky130_fd_sc_hd__decap_4",
        "sky130_fd_sc_hd__diode_2",
        "sky130_fd_sc_hd__fill_1",
        "sky130_fd_sc_hd__tapvpwrvgnd_1",
    ]


def test_second_run_fetches_nothing(tmp_path, monkeypatch):
    fixture = Fixture(tmp_path, monkeypatch, routes())
    first = fixture.execute()
    assert len(fixture.transport.calls) == len(set(fixture.transport.calls)) == 9
    fixture.transport.calls.clear()
    assert fixture.main() == 0
    assert fixture.transport.calls == []
    assert json.loads(fixture.output.read_text()) == first


@pytest.mark.parametrize(
    "status,exclusion", [(404, "absent"), (410, "expired"), (None, "unavailable")]
)
def test_missing_artifact_is_an_explicit_exclusion(
    tmp_path, monkeypatch, status, exclusion
):
    path = artifact("tt_um_ALU", "stats/synthesis-stats.txt")
    fixture = Fixture(tmp_path, monkeypatch, routes(**{path: None}))
    fixture.transport.status = status
    doc = fixture.execute()
    assert (doc["total"], doc["measured"], doc["excluded"]) == (4, 3, 1)
    assert "tt_um_ALU" not in fixture.remapped
    row = doc["designs"][1]
    assert row["macro"] == "tt_um_ALU"
    assert row["exclusion"] == exclusion
    assert RAW + path in row["exclusion_reason"]
    assert not {"authors", "klt", "difference"} & set(row)
    assert (row["repo"], row["commit"], row["license"]) == (
        PROJECTS[1]["repo"],
        PROJECTS[1]["commit"],
        LICENSE,
    )
    assert doc["filtered_joined"] == 3


@pytest.mark.parametrize(
    "override,reason",
    [
        ({"cells": 99}, "the cell types sum to 32; the printed Number of cells is 99"),
        ({"module": "tt_um_CKPope_top_gold"}, "no stat section for module"),
        ({"area": None}, "no Chip area printed"),
        ({"area_module": "other"}, "chip area is printed for module 'other'"),
    ],
)
def test_unparseable_stats_exclude_the_design(tmp_path, monkeypatch, override, reason):
    macro = "tt_um_CKPope_top"
    path = artifact(macro, "stats/synthesis-stats.txt")
    fixture = Fixture(
        tmp_path,
        monkeypatch,
        routes(**{path: stats(macro, AUTHORS[macro], **override)}),
    )
    doc = fixture.execute()
    assert (doc["measured"], doc["excluded"]) == (3, 1)
    row = doc["designs"][2]
    assert (row["macro"], row["exclusion"]) == (macro, "unparseable")
    assert reason in row["exclusion_reason"]


@pytest.mark.parametrize(
    "data,exclusion",
    [(commit_id("b" * 40), "commit_mismatch"), (b"{not json", "unparseable")],
)
def test_commit_id_of_another_commit_excludes_the_design(
    tmp_path, monkeypatch, data, exclusion
):
    macro = "tt_um_LFSR_shivam"
    path = artifact(macro, "commit_id.json")
    fixture = Fixture(tmp_path, monkeypatch, routes(**{path: data}))
    row = fixture.execute()["designs"][3]
    assert row["exclusion"] == exclusion
    if exclusion == "commit_mismatch":
        assert "b" * 40 in row["exclusion_reason"]
        assert PROJECTS[3]["commit"] in row["exclusion_reason"]


def test_liberty_must_reproduce_the_printed_area(tmp_path, monkeypatch):
    macro = "tt_um_8bitALU"
    histogram = AUTHORS[macro]
    path = artifact(macro, "stats/synthesis-stats.txt")
    fixture = Fixture(
        tmp_path,
        monkeypatch,
        routes(**{path: stats(macro, histogram, area=priced(histogram) + 1)}),
    )
    doc = fixture.execute()
    assert (doc["total"], doc["measured"], doc["filtered_joined"], doc["excluded"]) == (
        4,
        4,
        3,
        0,
    )
    row = doc["designs"][0]
    assert row["authors"]["cells"] == sum(histogram.values())
    assert row["authors"]["area_um2"] == float(priced(histogram) + 1)
    assert "filtered" not in row["authors"]
    assert "the Liberty prices the histogram at" in row["authors"]["unavailable_reason"]
    assert "filtered" in row["klt"]
    assert row["difference"] == {"raw": difference(row["klt"], row["authors"])}
    assert "filtered" in doc["designs"][1]["difference"]


def test_remapped_netlist_must_be_the_published_one(tmp_path, monkeypatch):
    fixture = Fixture(tmp_path, monkeypatch, routes())
    report, _ = fixture.runs["tt_um_8bitALU"]
    forged = netlist("tt_um_8bitALU", HOST).replace(b"(a)", b"(b)")
    fixture.runs["tt_um_8bitALU"] = (
        {**report, "netlist_sha256": sha256(forged)},
        forged,
    )
    doc = fixture.execute()
    row = doc["designs"][0]
    assert (doc["measured"], doc["filtered_joined"], doc["excluded"]) == (4, 3, 0)
    assert row["klt"]["unavailable_reason"] == (
        "re-mapped netlist is not the published baseline netlist"
    )
    assert "filtered" not in row["klt"]
    assert row["difference"] == {"raw": difference(row["klt"], row["authors"])}
    fixture.runs["tt_um_8bitALU"] = (
        {**report, "netlist_sha256": "0" * 64},
        netlist("tt_um_8bitALU", HOST),
    )
    row = fixture.execute()["designs"][0]
    assert row["klt"]["unavailable_reason"] == (
        "synthesis report describes a different netlist"
    )
    fixture.runs["tt_um_8bitALU"] = (
        {
            **report,
            "instance_count": 99,
            "instance_counts_by_type": {
                "sky130_fd_sc_hd__inv_1": 82,
                "sky130_fd_sc_hd__conb_1": 17,
            },
        },
        netlist("tt_um_8bitALU", HOST),
    )
    row = fixture.execute()["designs"][0]
    assert row["klt"]["unavailable_reason"] == (
        "re-mapped count or area differs from the published baseline"
    )
    published = json.loads(fixture.netlists.read_text())
    del published["designs"][0]["baseline_sha256"]
    fixture.netlists.write_text(json.dumps(published))
    fixture.runs["tt_um_8bitALU"] = (report, netlist("tt_um_8bitALU", HOST))
    row = fixture.execute()["designs"][0]
    assert row["klt"]["unavailable_reason"] == "no published baseline netlist digest"


def test_liberty_must_be_the_pinned_deck(tmp_path, monkeypatch, capsys):
    fixture = Fixture(tmp_path, monkeypatch, routes())
    fixture.lib.write_text(fixture.lib.read_text() + "\n")
    assert fixture.main() == 2
    error = json.loads(capsys.readouterr().out)
    assert error["schema_version"] == 1
    assert (
        "is not the baseline's sky130_fd_sc_hd__tt_025C_1v80 Liberty" in error["error"]
    )
    assert not fixture.output.exists()
    assert fixture.remapped == []


def test_shuttle_license_is_required(tmp_path, monkeypatch, capsys):
    artifacts = routes()
    del artifacts[RAW + "LICENSE"]
    fixture = Fixture(tmp_path, monkeypatch, artifacts)
    assert fixture.main() == 2
    assert "shuttle license unreadable" in json.loads(capsys.readouterr().out)["error"]
    fixture.transport.routes[RAW + "LICENSE"] = b"Proprietary. All rights reserved.\n"
    assert fixture.main() == 2
    assert "matches no known license" in json.loads(capsys.readouterr().out)["error"]
    assert not fixture.output.exists()


def test_one_sided_designs_are_exclusions(tmp_path, monkeypatch):
    a, b, c, d = PROJECTS
    only_authors = {**d, "macro": "tt_um_only_authors"}
    only_klt = {**d, "macro": "tt_um_only_klt", "commit": "c" * 40}
    unmeasured = {
        k: v
        for k, v in klt_row(c, KLT[c["macro"]]).items()
        if k not in ("instance_count", "area_um2")
    }
    unmeasured["exclusion_reason"] = "klt synthesize exit 4: abc_timeout"
    fixture = Fixture(
        tmp_path,
        monkeypatch,
        routes(
            **{
                artifact("tt_um_only_authors", "stats/synthesis-stats.txt"): stats(
                    "tt_um_only_authors", AUTHORS[d["macro"]]
                ),
                artifact("tt_um_only_authors", "commit_id.json"): commit_id(
                    d["commit"]
                ),
            }
        ),
    )
    fixture.write(
        "attribution.json",
        {
            "designs": [
                {**p, "title": f"title {p['macro']}", "author": "An Author"}
                for p in [a, b, c, only_authors]
            ]
        },
    )
    fixture.write("sample.json", {"id": "tt06", "projects": [a, b, c, only_authors]})
    fixture.set_baseline(
        [
            klt_row(a, KLT[a["macro"]]),
            klt_row(b, KLT[b["macro"]]),
            unmeasured,
            klt_row(only_klt, KLT[d["macro"]]),
        ]
    )
    doc = fixture.execute()
    assert (doc["total"], doc["measured"], doc["excluded"]) == (5, 2, 3)
    rows = {row["macro"]: row for row in doc["designs"]}
    assert [m for m in rows if "difference" in rows[m]] == [
        "tt_um_8bitALU",
        "tt_um_ALU",
    ]
    assert rows["tt_um_CKPope_top"]["exclusion"] == "klt_unmeasured"
    assert "abc_timeout" in rows["tt_um_CKPope_top"]["exclusion_reason"]
    assert rows["tt_um_only_authors"]["exclusion"] == "klt_unmeasured"
    assert (
        rows["tt_um_only_authors"]["exclusion_reason"]
        == "no baseline row joins on this repository and commit"
    )
    assert rows["tt_um_only_klt"]["exclusion"] == "not_in_sample"
    assert (rows["tt_um_only_klt"]["repo"], rows["tt_um_only_klt"]["commit"]) == (
        d["repo"],
        "c" * 40,
    )
    assert rows["tt_um_only_klt"]["license"] == LICENSE
    assert "tt_um_CKPope_top" not in fixture.remapped
    assert fixture.transport.calls.count(RAW + "LICENSE") == 1

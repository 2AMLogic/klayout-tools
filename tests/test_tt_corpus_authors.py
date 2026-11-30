"""Offline tests for `scripts/tt_corpus_authors.py` (#8181): no network, no klt."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest

from test_tt_corpus_baseline import LICENSE, PROJECTS

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests/corpus"
SHUTTLE_COMMIT = "4f8caad5f922725e81f85e38e301f856363efbde"
RAW = f"https://raw.githubusercontent.com/TinyTapeout/tinytapeout-06/{SHUTTLE_COMMIT}/"
PINNED = "Yosys 0.67+post (git sha1 b8e7da6f, Release, GNU /usr/bin/c++ 13.3.0)"
HOST = "Yosys 0.67+post (git sha1 b8e7da6f, Release, Clang /usr/bin/c++ 18.1.3)"
DECK = "sky130_fd_sc_hd__tt_025C_1v80"
APACHE = b"Apache License\nVersion 2.0, January 2004\n"
KEEP = object()
AREAS = {
    "sky130_fd_sc_hd__inv_1": "3.7536000000",
    "sky130_fd_sc_hd__nand2_1": "3.7536000000",
    "sky130_fd_sc_hd__buf_1": "3.7536000000",
    "sky130_fd_sc_hd__buf_2": "5.0048000000",
    "sky130_fd_sc_hd__conb_1": "3.7536000000",
    "sky130_fd_sc_hd__clkbuf_1": "3.7536000000",
    "sky130_fd_sc_hd__fill_1": "11.2608000000",
    "sky130_fd_sc_hd__tapvpwrvgnd_1": "3.7536000000",
    "sky130_fd_sc_hd__decap_4": "20.0192000000",
    "sky130_fd_sc_hd__diode_2": "8.7584000000",
}
AUTHORS = {
    "tt_um_8bitALU": {
        "sky130_fd_sc_hd__inv_1": 5,
        "sky130_fd_sc_hd__buf_1": 4,
        "sky130_fd_sc_hd__conb_1": 16,
    },
    "tt_um_ALU": {
        "sky130_fd_sc_hd__nand2_1": 3,
        "sky130_fd_sc_hd__buf_2": 1,
        "sky130_fd_sc_hd__clkbuf_1": 2,
        "sky130_fd_sc_hd__conb_1": 18,
    },
    "tt_um_CKPope_top": {
        "sky130_fd_sc_hd__inv_1": 1,
        "sky130_fd_sc_hd__fill_1": 2,
        "sky130_fd_sc_hd__tapvpwrvgnd_1": 3,
        "sky130_fd_sc_hd__decap_4": 4,
        "sky130_fd_sc_hd__diode_2": 5,
        "sky130_fd_sc_hd__conb_1": 17,
    },
    "tt_um_LFSR_shivam": {
        "sky130_fd_sc_hd__buf_1": 9,
        "sky130_fd_sc_hd__buf_2": 8,
        "sky130_fd_sc_hd__conb_1": 16,
        "sky130_fd_sc_hd__inv_1": 1,
    },
}
KLT = {
    "tt_um_8bitALU": {"sky130_fd_sc_hd__inv_1": 20, "sky130_fd_sc_hd__conb_1": 16},
    "tt_um_ALU": {"sky130_fd_sc_hd__nand2_1": 7, "sky130_fd_sc_hd__clkbuf_1": 2},
    "tt_um_CKPope_top": {"sky130_fd_sc_hd__inv_1": 30, "sky130_fd_sc_hd__buf_2": 1},
    "tt_um_LFSR_shivam": {"sky130_fd_sc_hd__inv_1": 6, "sky130_fd_sc_hd__conb_1": 16},
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def priced(histogram: dict[str, int]) -> Decimal:
    return sum(
        (count * Decimal(AREAS[n]) for n, count in histogram.items()), Decimal(0)
    )


def excluded(histogram: dict[str, int]) -> dict[str, int]:
    """The rule restated: buffers, tie cells and physical-only classes go."""
    return {
        n: c
        for n, c in histogram.items()
        if n.split("__")[1].startswith(
            ("buf_", "conb_", "tap", "fill", "decap", "diode")
        )
    }


def stats(
    macro: str,
    histogram: dict[str, int],
    *,
    module=None,
    cells=None,
    area=KEEP,
    area_module=None,
) -> bytes:
    """A Yosys ``stat`` section shaped like the shuttle's ``synthesis-stats.txt``."""
    module = module or macro
    printed = sum(histogram.values()) if cells is None else cells
    lines = [
        "63. Printing statistics.",
        "",
        f"=== {module} ===",
        "",
        "   Number of wires:                 39",
        "   Number of wire bits:             74",
        f"   Number of cells:                {printed}",
        *[f"     {name}       {count}" for name, count in histogram.items()],
        "",
    ]
    if area is KEEP:
        area = priced(histogram)
    if area is not None:
        lines.append(f"   Chip area for module '\\{area_module or module}': {area:f}")
    lines += ["", "69. Printing statistics.", "", f"=== {module}_gold ===", ""]
    return ("\n".join(lines) + "\n").encode()


def commit_id(commit: str) -> bytes:
    return json.dumps(
        {
            "app": "Tiny Tapeout tt06 d9a6d620",
            "commit": commit,
            "openlane_version": "OpenLane eaba5192c45aa333ab45216ce1773d75d539e9b3",
            "pdk_version": "open_pdks cd1748bb197f9b7af62a54507de6624e30363943",
        }
    ).encode()


def artifact(macro: str, name: str) -> str:
    return f"projects/{macro}/{name}"


def routes(*, macros=None, **override) -> dict[str, bytes]:
    """Every artifact of the sample's designs answers, except the overrides;
    an override of ``None`` removes the route."""
    out = {RAW + "LICENSE": APACHE}
    for project in PROJECTS:
        macro = project["macro"]
        if macros is not None and macro not in macros:
            continue
        for name, data in (
            ("stats/synthesis-stats.txt", stats(macro, AUTHORS[macro])),
            ("commit_id.json", commit_id(project["commit"])),
        ):
            data = override.get(artifact(macro, name), data)
            if data is not None:
                out[RAW + artifact(macro, name)] = data
    return out


def klt_row(project: dict, histogram: dict[str, int]) -> dict:
    return {
        **project,
        "license": LICENSE,
        "source_sha256": sha256(project["macro"].encode()),
        "instance_count": sum(histogram.values()),
        "area_um2": float(priced(histogram)),
    }


def netlist(macro: str, banner: str) -> bytes:
    return f"/* Generated by {banner} */\nmodule {macro}(a);\nendmodule\n".encode()


class FakeTransport:
    def __init__(self, routes: dict[str, bytes], error: type[Exception]) -> None:
        self.routes = routes
        self.error = error
        self.status: int | None = 404
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.routes:
            detail = "[Errno 104] Connection reset by peer"
            if self.status is not None:
                reason = "Not Found" if self.status == 404 else "Gone"
                detail = f"HTTP Error {self.status}: {reason}"
            raise self.error(f"{url}: {detail}")
        return self.routes[url]


class Fixture:
    """The script wired to fake artifacts and a fake ``klt synthesize``."""

    def __init__(self, tmp_path, monkeypatch, artifacts, *, host=HOST):
        monkeypatch.syspath_prepend(str(ROOT / "scripts"))
        import tt_corpus_authors as authors
        from tt_corpus_fetch import FetchError

        self.authors = authors
        self.tmp = tmp_path
        self.lib = liberty(tmp_path)
        self.host = host
        self.runs: dict[str, tuple[dict, bytes]] = {}
        self.remapped: list[str] = []
        self.transport = FakeTransport(artifacts, FetchError)
        self.output = tmp_path / "authors.json"
        monkeypatch.setattr(authors, "remap", self.remap)
        self.write(
            "attribution.json",
            {
                "designs": [
                    {**p, "title": f"title {p['macro']}", "author": "An Author"}
                    for p in PROJECTS
                ]
            },
        )
        self.write("sample.json", {"id": "tt06", "projects": PROJECTS})
        self.set_baseline([klt_row(p, KLT[p["macro"]]) for p in PROJECTS])

    def remap(self, cache, row):
        self.remapped.append(row["macro"])
        return self.runs[row["macro"]]

    def write(self, name: str, doc) -> Path:
        path = self.tmp / name
        path.write_text(json.dumps(doc))
        return path

    def set_baseline(self, designs, *, deck_hash=None):
        self.baseline = self.write(
            "baseline.json",
            {
                "schema_version": 1,
                "shuttle": "tt06",
                "total": len(designs),
                "measured": sum("instance_count" in row for row in designs),
                "excluded": sum("instance_count" not in row for row in designs),
                "pins": {
                    "yosys": PINNED,
                    "deck": {
                        "name": DECK,
                        "content_hash": "sha256:"
                        + (deck_hash or sha256(self.lib.read_bytes())),
                    },
                },
                "designs": designs,
            },
        )
        published = []
        for row in designs:
            macro = row["macro"]
            data = netlist(macro, self.host)
            histogram = KLT.get(macro, {"sky130_fd_sc_hd__inv_1": 1})
            self.runs[macro] = (
                {
                    "instance_count": row.get("instance_count"),
                    "area_um2": row.get("area_um2"),
                    "netlist_sha256": sha256(data),
                    "instance_counts_by_type": histogram,
                    "warnings": {"by_category": {}},
                },
                data,
            )
            published.append(
                {
                    "repo": row["repo"],
                    "commit": row["commit"],
                    "baseline_sha256": sha256(netlist(macro, PINNED)),
                }
            )
        self.netlists = self.write(
            "netlists.json", {"shuttle": "tt06", "designs": published}
        )

    def argv(self) -> list[str]:
        argv = [
            "--shuttle-repo",
            "TinyTapeout/tinytapeout-06",
            "--shuttle-commit",
            SHUTTLE_COMMIT,
            "--liberty",
            str(self.lib),
            "--cache-dir",
            str(self.tmp / "cache"),
            "--output",
            str(self.output),
        ]
        for key, path in (
            ("baseline", self.baseline),
            ("netlists", self.netlists),
            ("sample", self.tmp / "sample.json"),
            ("attribution", self.tmp / "attribution.json"),
        ):
            argv += [f"--{key}", str(path)]
        return argv

    def main(self) -> int:
        return self.authors.main(self.argv(), self.transport)

    def execute(self) -> dict:
        code = self.main()
        assert code == 0, self.output.read_text() if self.output.is_file() else code
        return json.loads(self.output.read_text())


def liberty(tmp_path: Path) -> Path:
    cells = "".join(
        f"  cell ({name}) {{ area : {area}; }}\n" for name, area in AREAS.items()
    )
    path = tmp_path / "cells.lib"
    path.write_text(f"library ({DECK}) {{\n{cells}}}\n")
    return path


def difference(mine: dict, theirs: dict) -> dict:
    change = Decimal(str(mine["area_um2"])) - Decimal(str(theirs["area_um2"]))
    return {
        "area_um2": float(change),
        "area_pct": float(Decimal(100) * change / Decimal(str(theirs["area_um2"]))),
        "cells": mine["cells"] - theirs["cells"],
    }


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

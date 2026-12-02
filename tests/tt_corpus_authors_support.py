"""Shared fixtures of the offline tests for `scripts/tt_corpus_authors.py` (#8181).

The fake artifacts, the fake ``klt synthesize`` and the `Fixture` that wires
the script to them. No network, no klt.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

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
        import tt_corpus_authors_pricing as pricing
        from tt_corpus_fetch import FetchError

        self.authors = authors
        self.tmp = tmp_path
        self.lib = liberty(tmp_path)
        self.host = host
        self.runs: dict[str, tuple[dict, bytes]] = {}
        self.remapped: list[str] = []
        self.transport = FakeTransport(artifacts, FetchError)
        self.output = tmp_path / "authors.json"
        monkeypatch.setattr(pricing, "remap", self.remap)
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

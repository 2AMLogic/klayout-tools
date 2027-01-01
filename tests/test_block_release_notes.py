"""Release notes rendered for shapes the example block does not have (issue
#12407): partitioned rows, redacted or absent DRC coverage, and a release
with nothing unmet. The notes of a packed block are checked against its
files in ``tests/test_block_release_pack.py``.
"""

from __future__ import annotations

from klayout_tools.release_notes import PRERELEASE_NOTICE, render_notes

PROVENANCE = {
    "block": "mixed-block",
    "kind": "mixed-signal",
    "pdk": {"name": "gf180mcuD", "revision": "open_pdks abc"},
    "source": {
        "commit": "c" * 40,
        "origin": "git",
        "dirty": False,
        "untracked_inputs": [],
    },
    "tools": {"klt_version": "1.2.3", "klayout_version": "0.30.14"},
    "release_status": "prerelease",
    "layout": {
        "top_cell": "top",
        "source": {
            "file": "layout.gds.gz",
            "packaged_encoding": "gzip",
            "content_hash": "sha256:" + "1" * 64,
        },
    },
    "files": [{"file": "layout.gds.gz", "role": "layout_gds"}, "not an entry"],
}


def _row(item, status, partition=None, reason=None, citation=None):
    return {
        "tier": "T1",
        "id": item,
        "title": f"Item {item}",
        "partition": partition,
        "status": status,
        "reason": reason,
        "citation": citation,
    }


def _notes(rows, **provenance) -> str:
    report = {
        "tier": None,
        "t1_met_count": 1,
        "t1_item_count": len(rows),
        "build_t1_item_count": len(rows),
        "items": rows,
    }
    digests = {"layout.gds.gz": "2" * 64, "unlisted.bin": "3" * 64}
    return render_notes({**PROVENANCE, **provenance}, report, {}, digests).decode()


def test_partitioned_rows_are_named_by_partition():
    notes = _notes(
        [
            _row(3, "met", "analog", citation={"file": "a.drc.json", "kind": "drc"}),
            _row(3, "unmet", "digital", reason="check_failed"),
        ]
    )

    assert "- #3 Item 3 (analog)\n" in notes
    assert "- #3 Item 3 (digital) -- `check_failed`" in notes
    assert notes.startswith(f"# mixed-block -- pre-release\n\n> {PRERELEASE_NOTICE}")
    assert "- **PDK:** `gf180mcuD`, revision `open_pdks abc`" in notes


def test_coverage_is_quoted_whatever_shape_the_signoff_report_gives_it():
    redacted = {"count": 4, "sha256": "d" * 64}
    coverage = {
        "rules_skipped": redacted,
        "deck_scope": [f"chapter{n}" for n in range(3)],
        "layers_in_stream_without_rules": [f"{n}/0" for n in range(20)],
    }
    citation = {
        "file": "drc.json",
        "kind": "drc",
        "check_status": "clean",
        "coverage": coverage,
    }
    notes = _notes([_row(3, "met", citation=citation)])

    assert f"- `rules_skipped`: `{redacted}`" in notes
    assert "- `deck_scope` (3): `chapter0`, `chapter1`, `chapter2`" in notes
    # A long list is folded, with every name still there.
    assert "- `layers_in_stream_without_rules` (20):\n\n  <details>" in notes
    assert all(f"`{n}/0`" in notes for n in range(20))

    bare = _notes([_row(3, "met", citation={"file": "drc.json", "kind": "drc"})])
    assert "- the signoff report quotes no coverage for this citation" in bare

    uncited = _notes([_row(3, "unmet", reason="no_evidence")])
    assert "No DRC report is cited, so nothing is known about DRC coverage." in uncited


def test_the_file_table_lists_every_digest_and_names_known_roles():
    notes = _notes([])

    assert f"| `layout.gds.gz` | layout, compressed GDSII | `{'2' * 64}` |" in notes
    assert f"| `unlisted.bin` | None | `{'3' * 64}` |" in notes
    assert "### Met\n\n- none" in notes and "### Not met\n\n- none" in notes
    assert "![layout overview](render-overview.png)" in notes

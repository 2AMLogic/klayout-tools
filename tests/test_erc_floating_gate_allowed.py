"""``floating_gate_allowed`` spec key (issue #4820): a disclosed per-gate
carve-out for ``erc.floating_gate``, and its per-entry ``input_content_hash``
layout pin (issue #10829). Split from ``test_erc.py`` to respect the
file-size ratchet."""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

import klayout_tools.erc_disclosure as erc_disclosure
from klayout_tools._digest import content_hash
from klayout_tools.erc import ErcError, run_erc
from klayout_tools.erc_disclosure import excuse_floating_gates, floating_gate_input_hash

DBU = 0.001
GATES = ((0, 0.5), (10, 10.5), (1.5, 3))
GATES_B = ((0, 0.5), (1.5, 3))


def _um(v):
    return round(v / DBU)


def _layout(path, gates=GATES):
    """Three uncontacted gates: gate0 at x 0-0.5 (inside the box 0-2),
    gate1 at x 10-10.5 (outside), gate2 at x 1.5-3 (straddles the box
    edge). A li1 box far away keeps the li1 layer present. ``gates``
    overrides the ``(x0, x1)`` pairs."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    poly = layout.layer(1, 0)
    li1 = layout.layer(3, 0)
    for x0, x1 in gates:
        top.shapes(poly).insert(kdb.Box.new(_um(x0), _um(0), _um(x1), _um(1)))
    top.shapes(li1).insert(kdb.Box.new(_um(50), _um(50), _um(51), _um(51)))
    layout.write(str(path))


def _spec(path, allowed="absent"):
    spec = {
        "stackup": [
            {"name": "poly", "layer": "1/0", "role": "gate"},
            {"name": "li1", "layer": "3/0"},
        ],
    }
    if allowed != "absent":
        spec["floating_gate_allowed"] = allowed
    path.write_text(json.dumps(spec))


def _run(tmp_path, allowed="absent", **kw):
    gds, spec = tmp_path / "t.gds", tmp_path / "t.erc.json"
    _layout(gds)
    if callable(allowed):
        allowed = allowed(gds)
    _spec(spec, allowed)
    return run_erc(str(gds), str(spec), **kw)


def _floating(report):
    return sorted(
        f["gate_id"] for f in report["erc_findings"] if f["rule"] == "erc.floating_gate"
    )


BOX = {"box": [-1, -1, 2, 2], "reason": "LIG-only dummy gates"}
_PIN = {**BOX, "input_content_hash": "sha256:" + "0" * 64}


def _pin(gds, entry=BOX):
    """``entry`` pinned to the content hash of the layout file at ``gds``."""
    return {**entry, "input_content_hash": content_hash(str(gds))}


def _ab_pair(tmp_path, entries):
    """The issue's A/B pair under one spec, as ``(layout, spec)`` paths:
    layout A is written so ``entries`` (a callable taking its path) can pin
    to its content hash, then layout B (:data:`GATES_B`) replaces it --
    gate0's rectangle gone and gate1's moved into its place, so the *other*
    gate is the first one and takes the id ``gate0``; gate2 is unchanged."""
    gds, spec = tmp_path / "t.gds", tmp_path / "t.erc.json"
    _layout(gds)
    a_entries = entries(gds)
    _layout(gds, GATES_B)
    _spec(spec, a_entries)
    return str(gds), str(spec)


def _ab_run(tmp_path, entries, **kw):
    return run_erc(*_ab_pair(tmp_path, entries), **kw)


def test_inside_excused_partial_and_outside_still_flagged(tmp_path):
    report = _run(tmp_path, [BOX])
    assert _floating(report) == ["gate1", "gate2"]
    entry = report["provenance"]["floating_gate_allowed"][0]
    assert entry["matched_gates"] == 1
    assert entry["gates"][0]["gate_id"] == "gate0"
    assert entry["reason"] == "LIG-only dummy gates"
    cov = report["erc_coverage"]
    assert {
        "id": 'erc.floating_gate:["gate0"]',
        "reason": "floating_gate_disclosed",
    } in (cov["inapplicable"])
    assert 'erc.floating_gate:["gate0"]' not in cov["checked"]
    assert report["erc_finding_count"] == 2


def test_unused_box_reports_zero_matches(tmp_path):
    report = _run(tmp_path, [{"box": [100, 100, 101, 101], "reason": "stale"}])
    assert _floating(report) == ["gate0", "gate1", "gate2"]
    assert report["provenance"]["floating_gate_allowed"][0]["matched_gates"] == 0


def _without_spec_hash(report):
    """The report minus the spec-file digest (the spec text differs by the
    key under test, so its hash legitimately does)."""
    text = json.dumps(report, sort_keys=True)
    return re.sub(r'"sha256:[0-9a-f]{64}"', '"sha256:X"', text)


def test_undeclared_is_byte_identical(tmp_path):
    absent = _run(tmp_path)
    for empty in (None, []):
        other = _run(tmp_path, empty)
        assert _without_spec_hash(other) == _without_spec_hash(absent)
    assert "floating_gate_allowed" not in absent["provenance"]


def test_findings_only_parity(tmp_path):
    full = _run(tmp_path, [BOX])
    fast = _run(tmp_path, [BOX], findings_only=True)
    assert _floating(fast) == _floating(full)
    assert (
        fast["provenance"]["floating_gate_allowed"]
        == full["provenance"]["floating_gate_allowed"]
    )


def test_compact_coverage_stays_consistent(tmp_path):
    report = _run(tmp_path, [BOX], findings_only=True, compact=True)
    cov = report["erc_coverage"]
    assert [c for c in cov["checked"] if c.startswith("erc.floating_gate")]
    assert any(r["reason"] == "floating_gate_disclosed" for r in cov["inapplicable"])


def test_overlapping_boxes_first_match_wins(tmp_path):
    other = {"box": [-1, -1, 1, 2], "reason": "second"}
    report = _run(tmp_path, [BOX, other])
    counts = [e["matched_gates"] for e in report["provenance"]["floating_gate_allowed"]]
    assert counts == [1, 0]


@pytest.mark.parametrize(
    "bad",
    [
        {"box": [0, 0, 1, 1]},
        {"box": [0, 0, 1, 1], "reason": " "},
        {"box": [1, 1, 0, 0], "reason": "x"},
        {"box": [0, 0, 1], "reason": "x"},
        {"reason": "x"},
        {"box": [0, 0, 1, 1], "reason": "x", "extra": 1},
        "nope",
    ],
)
def test_malformed_entries_are_spec_errors(tmp_path, bad):
    with pytest.raises(ErcError):
        _run(tmp_path, [bad])


def test_non_array_is_spec_error(tmp_path):
    with pytest.raises(ErcError):
        _run(tmp_path, {"box": [0, 0, 1, 1], "reason": "x"})


def test_unpinned_entry_echoes_no_pin(tmp_path):
    entry = _run(tmp_path, [BOX])["provenance"]["floating_gate_allowed"][0]
    assert set(entry) == {"box", "reason", "gates", "matched_gates"}


def test_entry_pinned_to_this_layout_excuses_as_an_unpinned_one(tmp_path):
    pinned = _run(tmp_path, lambda gds: [_pin(gds)])
    unpinned = _run(tmp_path, [BOX])
    entry = pinned["provenance"]["floating_gate_allowed"][0]
    run_hash = pinned["provenance"]["input"]["content_hash"]
    assert entry.pop("input_content_hash") == run_hash
    assert "status" not in entry
    assert entry == unpinned["provenance"]["floating_gate_allowed"][0]
    for key in ("erc_findings", "erc_coverage", "erc_status", "status"):
        assert pinned[key] == unpinned[key]


def test_entry_pinned_to_another_layout_excuses_nothing(tmp_path):
    """On layout B another gate sits in the box and takes the id ``gate0``.
    Unpinned, the entry excuses it with layout A's reason; pinned to A, it
    excuses nothing and that gate stays an ordinary, checked finding."""
    stale = _ab_run(tmp_path, lambda gds: [_pin(gds)])
    assert _floating(stale) == ["gate0", "gate1"]
    assert stale["erc_finding_count"] == 2
    cov = stale["erc_coverage"]
    assert 'erc.floating_gate:["gate0"]' in cov["checked"]
    assert all(r["reason"] != "floating_gate_disclosed" for r in cov["inapplicable"])
    entry = stale["provenance"]["floating_gate_allowed"][0]
    assert entry["status"] == "layout_mismatch"
    assert (entry["matched_gates"], entry["gates"]) == (0, [])
    assert entry["reason"] == "LIG-only dummy gates"
    assert entry["input_content_hash"] != stale["provenance"]["input"]["content_hash"]

    unpinned = _ab_run(tmp_path, lambda gds: [BOX])
    assert _floating(unpinned) == ["gate1"]
    excused = unpinned["provenance"]["floating_gate_allowed"][0]["gates"][0]
    assert excused["gate_id"] == "gate0"


def test_stale_entry_falls_through_to_a_later_box(tmp_path):
    other = {"box": [-1, -1, 2, 2], "reason": "re-derived on layout B"}
    report = _ab_run(tmp_path, lambda gds: [_pin(gds), other])
    assert _floating(report) == ["gate1"]
    stale, live = report["provenance"]["floating_gate_allowed"]
    assert (stale["status"], stale["matched_gates"], stale["gates"]) == (
        "layout_mismatch",
        0,
        [],
    )
    assert "status" not in live
    assert live["matched_gates"] == 1
    assert live["gates"][0]["gate_id"] == "gate0"
    assert {
        "id": 'erc.floating_gate:["gate0"]',
        "reason": "floating_gate_disclosed",
    } in report["erc_coverage"]["inapplicable"]


def test_stale_pin_findings_only_parity(tmp_path):
    gds, spec = _ab_pair(tmp_path, lambda gds: [_pin(gds)])
    full = run_erc(gds, spec)
    fast = run_erc(gds, spec, findings_only=True)
    assert _floating(fast) == _floating(full) == ["gate0", "gate1"]
    for report in (full, fast):
        assert 'erc.floating_gate:["gate0"]' in report["erc_coverage"]["checked"]
    assert (
        fast["provenance"]["floating_gate_allowed"]
        == full["provenance"]["floating_gate_allowed"]
    )


def test_layout_is_hashed_for_the_matcher_only_when_an_entry_pins(monkeypatch):
    hashed = []
    monkeypatch.setattr(
        erc_disclosure,
        "content_hash",
        lambda path: hashed.append(path) or "sha256:" + "0" * 64,
    )
    assert floating_gate_input_hash([BOX], "t.gds") is None
    assert hashed == []
    pinned = floating_gate_input_hash([_PIN], "t.gds")
    assert (pinned, hashed) == ("sha256:" + "0" * 64, ["t.gds"])


def test_pin_without_a_run_digest_matches_nothing():
    excused, echo = excuse_floating_gates([], [_PIN], DBU, None, "missing.gds")
    assert excused == set()
    assert echo[0]["status"] == "layout_mismatch"


@pytest.mark.parametrize(
    "bad",
    [
        None,
        7,
        ["sha256:" + "0" * 64],
        "",
        "0" * 64,
        "sha256:",
        "sha256:" + "0" * 63,
        "sha256:" + "0" * 65,
        "sha256:" + "g" * 64,
        "sha256:" + "A" * 64,
        "SHA256:" + "0" * 64,
        " sha256:" + "0" * 64,
    ],
)
def test_malformed_input_content_hash_is_spec_error(tmp_path, bad):
    with pytest.raises(
        ErcError, match=r"floating_gate_allowed\[1\]\.input_content_hash"
    ):
        _run(tmp_path, [BOX, {**BOX, "input_content_hash": bad}])

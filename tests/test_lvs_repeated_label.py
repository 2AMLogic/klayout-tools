"""Repeated-label pin families (``PAD``/``PAD$1``/...) in ``run_lvs``
(issue #4798): not name-anchored, and a mismatch is retried once with neutral
names. Lives apart from ``test_lvs.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import test_lvs as base
from klayout_tools.lvs import run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def _tolerance_report(tmp_path, layout_text, reference_text, top="inv", **extra):
    request = {
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", layout_text),
            "top": top,
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.spice", reference_text),
            "top": top,
        },
        **extra,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return run_lvs(str(path))


_REPEATED_LABEL_LAYOUT_SPICE = """
.subckt top PAD PAD$1 DOUT DOUT$1 VSS
M1 DOUT PAD VSS VSS nfet W=1U L=1U
M2 DOUT$1 PAD$1 VSS VSS nfet W=1U L=1U
.ends
"""

#: Same two identical units, but the `$k` numbering pairs `PAD` with `DOUT$1`
#: (extractor order, issue #4798) instead of `DOUT`.
_REPEATED_LABEL_REFERENCE_SPICE = """
.subckt top PAD PAD$1 DOUT DOUT$1 VSS
M1 DOUT$1 PAD VSS VSS nfet W=1U L=1U
M2 DOUT PAD$1 VSS VSS nfet W=1U L=1U
.ends
"""


def _repeated_label_report(tmp_path, layout, reference, **options):
    return _tolerance_report(
        tmp_path,
        layout,
        reference,
        top="top",
        options={"anchor_top_level_pins": True, **options},
    )


def test_run_lvs_repeated_label_pin_family_is_not_name_anchored(tmp_path):
    """Issue #4798: `PAD`/`PAD$1` are one repeated label whose `$k` pairing is
    extractor-order dependent, so identical units must not be mismatched by a
    swapped pairing; the skip is disclosed."""
    report = _repeated_label_report(
        tmp_path, _REPEATED_LABEL_LAYOUT_SPICE, _REPEATED_LABEL_REFERENCE_SPICE
    )

    assert report["status"] == "match"
    (entry,) = [
        m
        for m in report["mismatches"]
        if m["category"] == "topology.top_level_pins_anchored"
    ]
    assert entry["severity"] == "warning"
    assert entry["details"]["skipped_repeated_label_pins"] == ["DOUT", "PAD"]
    assert entry["details"]["pins"] == ["VSS"]
    assert "extractor-order dependent" in entry["description"]


def test_run_lvs_repeated_label_swapped_pairing_matches_with_anchoring_off(tmp_path):
    """Issue #4798: the false mismatch is the comparer's name tie-break, so it
    happens with anchoring off too; the neutral-name retry matches and says so."""
    report = _repeated_label_report(
        tmp_path,
        _REPEATED_LABEL_LAYOUT_SPICE,
        _REPEATED_LABEL_REFERENCE_SPICE,
        anchor_top_level_pins=False,
    )

    assert report["status"] == "match"
    (entry,) = [
        m
        for m in report["mismatches"]
        if m["category"] == "topology.top_level_pins_anchored"
    ]
    assert entry["severity"] == "warning"
    assert entry["details"]["repeated_label_pin_families"] == ["DOUT", "PAD"]


def test_run_lvs_repeated_label_structurally_different_units_still_mismatch(tmp_path):
    """The retry is topology-only, so a genuinely different unit still fails
    and the first-pass findings are reported."""
    different = _REPEATED_LABEL_REFERENCE_SPICE.replace(
        "M2 DOUT PAD$1 VSS VSS nfet", "M2 DOUT PAD$1 PAD$1 VSS nfet"
    )
    for anchoring in (True, False):
        report = _repeated_label_report(
            tmp_path,
            _REPEATED_LABEL_LAYOUT_SPICE,
            different,
            anchor_top_level_pins=anchoring,
        )
        assert report["status"] == "mismatch"
        assert report["error_count"] >= 1
        assert not any(
            "repeated_label_pin_families" in (m.get("details") or {})
            for m in report["mismatches"]
        )


def test_run_lvs_hint_on_a_repeated_label_survives_the_retry(tmp_path):
    """Issue #10604: the retry compares under temporary names, so a confirmed
    `hints.same_nets` pair on a renamed net was reported as `hints.rejected`,
    and the renamed nets had no ids."""

    def units(*outputs):
        cards = "".join(
            f"M{k} DOUT{out} PAD{gate} VSS VSS nfet W=1U L=1U\n"
            for k, (gate, out) in enumerate(zip(("", "$1", "$2"), outputs, strict=True))
        )
        return f".subckt top PAD PAD$1 PAD$2 DOUT DOUT$1 DOUT$2 VSS\n{cards}.ends\n"

    report = _repeated_label_report(
        tmp_path,
        units("", "$1", "$2"),
        units("", "$2", "$1"),
        anchor_top_level_pins=False,
    )
    hinted = _tolerance_report(
        tmp_path,
        units("", "$1", "$2"),
        units("", "$2", "$1"),
        top="top",
        options={"anchor_top_level_pins": False},
        hints={"same_nets": [["PAD", "PAD"]]},
    )

    for matched in (report, hinted):
        assert matched["status"] == "match"
        assert matched["error_count"] == 0
        assert any(
            "repeated_label_pin_families" in (m.get("details") or {})
            for m in matched["mismatches"]
        )
        for row in matched["net_correspondence"]:
            assert row["layout_id"] is not None
            assert row["reference_id"] is not None


def test_run_lvs_lone_suffixed_pin_stays_anchored(tmp_path):
    """A single pin literally named `X$1` with no `X` sibling is not a family."""
    layout = ".subckt top A$1 B VSS\nM1 B A$1 VSS VSS nfet W=1U L=1U\n.ends\n"
    report = _repeated_label_report(tmp_path, layout, layout)

    (entry,) = [
        m
        for m in report["mismatches"]
        if m["category"] == "topology.top_level_pins_anchored"
    ]
    assert entry["details"]["pins"] == ["A$1", "B", "VSS"]
    assert "skipped_repeated_label_pins" not in entry["details"]


def test_run_lvs_anchoring_discloses_layout_only_pins(tmp_path):
    """Issue #5396: layout top-level pins with no same-named reference pin
    (DEF-named internal nets) are listed additively in the anchoring entry's
    `details`; a run without any omits the keys entirely."""
    extra = base._MACRO_BUS_LAYOUT_SPICE.replace(
        ".subckt top din[3] din[2] din[1] din[0] dout",
        ".subckt top din[3] din[2] din[1] din[0] dout n_int2 n_int1",
    )
    report = run_lvs(base._macro_bus_request(tmp_path / "extra", extra))
    (entry,) = [
        m
        for m in report["mismatches"]
        if m["category"] == "topology.top_level_pins_anchored"
    ]
    assert entry["details"]["pins"] == ["DIN[0]", "DIN[1]", "DIN[2]", "DIN[3]", "DOUT"]
    assert entry["details"]["layout_only_pins"] == ["N_INT1", "N_INT2"]
    assert entry["details"]["layout_only_pin_count"] == 2
    assert entry["details"]["layout_only_pins_truncated"] is False

    clean = run_lvs(base._macro_bus_request(tmp_path / "clean"))
    (clean_entry,) = [
        m
        for m in clean["mismatches"]
        if m["category"] == "topology.top_level_pins_anchored"
    ]
    assert "layout_only_pins" not in clean_entry["details"]


#: The swapped-pairing fixture with both units' tie node named on each side
#: (`LO` on the layout, the reference constant `__CONST0__` on the reference)
#: so `hints.constant_nets` has a pair to bind.
_TIED_REPEATED_LABEL_LAYOUT_SPICE = _REPEATED_LABEL_LAYOUT_SPICE.replace(
    "VSS VSS nfet", "LO VSS nfet"
)
_TIED_REPEATED_LABEL_REFERENCE_SPICE = _REPEATED_LABEL_REFERENCE_SPICE.replace(
    "VSS VSS nfet", "__CONST0__ VSS nfet"
)


def test_run_lvs_constant_nets_replayed_on_repeated_label_retry(tmp_path, monkeypatch):
    """Issue #8811: the repeated-label retry builds its comparer through the
    same setup as the first pass and the tolerance retry, so the caller's
    `hints.constant_nets` bindings are re-applied on a fresh comparer for the
    retry too -- a retry that dropped them would decide on topology alone."""
    from klayout_tools import lvs as lvs_module

    applied = []
    real = lvs_module._apply_constant_nets

    def spy(comparer, *args, **kwargs):
        result = real(comparer, *args, **kwargs)
        applied.append((comparer, len(result[0])))
        return result

    monkeypatch.setattr(lvs_module, "_apply_constant_nets", spy)

    report = _tolerance_report(
        tmp_path,
        _TIED_REPEATED_LABEL_LAYOUT_SPICE,
        _TIED_REPEATED_LABEL_REFERENCE_SPICE,
        top="top",
        options={"anchor_top_level_pins": True},
        hints={"constant_nets": {"__CONST0__": "LO"}},
    )

    assert [count for _, count in applied] == [1, 1]  # first pass + retry pass
    assert applied[0][0] is not applied[1][0]  # each pass on its own comparer
    assert report["status"] == "match"
    assert any(
        "repeated_label_pin_families" in (m.get("details") or {})
        for m in report["mismatches"]
    )

"""``klt lvs`` ``layout.label_scope``: which cell's labels name nets (issue #9298).

Inline extraction is flat, so by default a label inside an instanced
sub-cell lands on whatever parent net touches it and joins its string onto
that net's name. The buffer of ``tests/helpers/label_scope_fixtures.py`` --
two labelled inverters under a top cell with its own interface labels --
promotes the net between the child pins as an ``A,Y`` layout pin the
reference never declares. ``"top"`` names nets from the top cell's labels
only, so the compare matches a flat reference; the report echoes the scope
and discloses the flat extraction. Split from ``test_lvs.py`` (at its
per-file size ceiling); the ``--rerun`` replay is covered in
``test_lvs_pin_options_replay.py``.
"""

from __future__ import annotations

import pytest

from helpers.label_scope_fixtures import (
    BUF2_FLAT_REFERENCE,
    BUF2_HIER_REFERENCE,
    write_buf_gds,
)
from klayout_tools import lvs
from klayout_tools.lvs import LvsError, run_lvs
from test_lvs import _write, _write_request


@pytest.fixture
def tmp_path(tmp_path):
    """``test_lvs.py``'s own override: seed a ``.git`` marker."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _buf2_lvs(tmp_path, reference: str, **layout_and_options) -> dict:
    """``run_lvs`` of the labelled-inverter buffer against ``reference``; the
    keyword arguments other than ``options`` are ``request.layout`` fields."""
    options = layout_and_options.pop("options", None)
    gds = write_buf_gds(tmp_path / "buf.gds")
    reference_path = _write(tmp_path / "ref.spice", reference)
    request = {
        "layout": {"file": gds, "deck": "sky130", **layout_and_options},
        "reference": {"netlist": reference_path, "top": "buf2"},
    }
    if options is not None:
        request["options"] = options
    return run_lvs(_write_request(tmp_path / "request.json", request))


def test_label_scope_top_matches_a_flat_reference_where_child_labels_leak(tmp_path):
    """Issue #9298: the child pin labels promote the net between them as
    ``A,Y`` and each well as ``VPB`` -- layout-only pins the reference does
    not declare, a mismatch under ``options.strict_top_level_pin_count``.
    ``layout.label_scope: "top"`` names nets from the top cell's labels only:
    five pins against five, a match, with the flat extraction and the scope
    disclosed."""
    recursive = _buf2_lvs(tmp_path, BUF2_FLAT_REFERENCE)

    assert recursive["counts"]["pins"]["layout"] == 8
    assert recursive["pin_set_difference"]["layout_only_pins"] == ["A,Y", "VPB"]
    assert "label_scope" not in recursive
    strict = _buf2_lvs(
        tmp_path, BUF2_FLAT_REFERENCE, options={"strict_top_level_pin_count": True}
    )
    assert strict["status"] == "mismatch"
    assert any(m["category"] == lvs.CATEGORY_PIN_COUNT for m in strict["mismatches"])

    scoped = _buf2_lvs(tmp_path, BUF2_FLAT_REFERENCE, label_scope="top")

    assert scoped["status"] == "match"
    assert scoped["counts"]["pins"] == {"layout": 5, "reference": 5, "matched": 5}
    assert scoped["pin_set_difference"]["layout_only_pins"] == []
    assert scoped["label_scope"] == "top"
    (notice,) = [w for w in scoped["warnings"] if "extraction is flat" in w]
    assert "every cell under 'BUF' is inlined into the top circuit" in notice
    assert "layout.label_scope top named nets from the 4 label text(s)" in notice
    assert "12 label text(s) inside instanced sub-cells" in notice


def test_label_scope_top_compares_a_hierarchical_reference_once_flattened(tmp_path):
    """The layout side stays flat whatever ``options.flatten_layout`` says; a
    hierarchy-bearing reference matches once ``options.flatten_reference``
    inlines it, and the flat-extraction notice is reported either way."""
    for flatten_reference in (False, True):
        report = _buf2_lvs(
            tmp_path,
            BUF2_HIER_REFERENCE,
            label_scope="top",
            options={"flatten_layout": False, "flatten_reference": flatten_reference},
        )

        assert report["label_scope"] == "top"
        assert report["options"]["flatten_layout"] is False
        assert any("extraction is flat" in w for w in report["warnings"])
        flattened = [
            m
            for m in report["mismatches"]
            if m["category"] == lvs.CATEGORY_TOPOLOGY_FLATTENED
        ]
        if flatten_reference:
            assert report["status"] == "match"
            assert len(flattened) == 1
        else:
            assert report["status"] == "mismatch"
            assert flattened == []


def test_label_scope_is_rejected_where_it_cannot_apply(tmp_path):
    """A value other than the string ``"top"``, the pre-extracted
    ``layout.netlist`` shape (its names were fixed when it was extracted), a
    layout without ``deck``, and the ``klayout-runset`` engine (the runset
    owns its extraction) are all request errors, never silently dropped. An
    explicit ``null`` is the unset default: accepted, and not echoed."""
    gds = write_buf_gds(tmp_path / "buf.gds")
    reference_path = _write(tmp_path / "ref.spice", BUF2_FLAT_REFERENCE)

    def _run(layout: dict, engine: str = "klayout") -> dict:
        request = {"layout": layout, "reference": {"netlist": reference_path}}
        if engine != "klayout":
            request["engine"] = engine
        return run_lvs(_write_request(tmp_path / "request.json", request))

    for value in ("recursive", "TOP", True, ["top"]):
        with pytest.raises(
            LvsError, match="request.layout.label_scope must be the string 'top'"
        ):
            _run({"file": gds, "deck": "sky130", "label_scope": value})
    with pytest.raises(LvsError, match="label_scope applies only to inline extraction"):
        _run({"netlist": reference_path, "deck": "sky130", "label_scope": "top"})
    with pytest.raises(LvsError, match="label_scope requires request.layout.deck"):
        _run({"file": gds, "label_scope": "top"})
    with pytest.raises(LvsError, match="layout.label_scope is not supported by engine"):
        _run({"file": gds, "label_scope": "top"}, engine="klayout-runset")

    unscoped = _run({"file": gds, "deck": "sky130", "label_scope": None})
    assert "label_scope" not in unscoped

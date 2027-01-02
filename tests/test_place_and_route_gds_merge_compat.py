"""Tests that the P&R GDS merge avoids klayout-version-specific APIs.

``Layout.read_bytes``/``Layout.write_bytes`` are klayout 0.30-only (issue
#5768): ``klayout`` 0.28.x lacks them, so ``_merge_gds_view``'s
re-serialization round trip must use the plain ``Layout.read``/``write``
forms, which exist on every supported klayout module. Split out of
``tests/test_place_and_route.py`` so the new coverage carries no entry in
that file's own per-file size ratchet (``file-size-baseline.json``).
"""

from __future__ import annotations

import pytest

from klayout_tools import place_and_route_gds_merge as merge

kdb = pytest.importorskip("klayout.db")


def test_merge_gds_view_avoids_read_bytes_write_bytes(tmp_path):
    """`_merge_gds_view` must not use the 0.30-only `Layout.read_bytes` /
    `write_bytes` (issue #5768): `klayout` 0.28.x lacks them."""
    src = kdb.Layout()
    src.dbu = 0.001
    top = src.create_cell("blk")
    top.shapes(src.layer(1, 0)).insert(kdb.Box(0, 0, 100, 100))
    gds = tmp_path / "view.gds"
    src.write(str(gds))

    class NoBytesLayout(kdb.Layout):
        def read_bytes(self, *a, **k):
            raise AttributeError("read_bytes")

        def write_bytes(self, *a, **k):
            raise AttributeError("write_bytes")

    class _Kdb:
        def __getattr__(self, name):
            return NoBytesLayout if name == "Layout" else getattr(kdb, name)

    main = NoBytesLayout()
    main.dbu = 0.0005
    merge._merge_gds_view(_Kdb(), main, str(gds))
    cell = main.cell("blk")
    assert cell is not None
    box = cell.bbox()
    assert main.dbu == 0.0005
    assert (box.width(), box.height()) == (200, 200)


def test_merge_reads_each_layer_map_once_per_invocation(tmp_path, monkeypatch):
    from test_place_and_route import _tie_cell_merge_inputs, _write_tie_cell_def

    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(def_path, nets="- tied ( u_tie1 HI ) + USE SIGNAL ;\n")
    read_map = merge._lef_net_layer_gds_map
    calls = []

    def observe(path, purposes=("NET",)):
        calls.append((path, purposes))
        return read_map(path, purposes)

    monkeypatch.setattr(merge, "_lef_net_layer_gds_map", observe)
    for i in range(2):
        calls.clear()
        result = merge._merge_def_to_gds(
            def_path=str(def_path), out_path=str(tmp_path / f"merged-{i}.gds"), **inputs
        )
        assert result["def_net_names"]["single_pin_markers"] == 1
        assert calls == [(result["path"], ("NET",)), (result["path"], ("NET", "VIA"))]


def test_read_routed_def_keeps_the_foreign_frame_shift(tmp_path):
    """A macro's ``FOREIGN`` point shifts its placement in the merged GDS
    (issue #11837): the merge's reader keeps the default macro resolution,
    and only the supply-pin contact check ignores ``FOREIGN``."""
    (tmp_path / "tech.lef").write_text(
        "VERSION 5.8 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\nEND LIBRARY\n",
        encoding="utf-8",
    )
    (tmp_path / "blk.lef").write_text(
        "VERSION 5.8 ;\nMACRO blk\n  CLASS BLOCK ;\n  FOREIGN blk 2 3 ;\n"
        "  ORIGIN 0 0 ;\n  SIZE 10 BY 10 ;\nEND blk\nEND LIBRARY\n",
        encoding="utf-8",
    )
    (tmp_path / "top.def").write_text(
        "VERSION 5.8 ;\nDESIGN top ;\nUNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 100000 100000 ) ;\nCOMPONENTS 1 ;\n"
        "    - u_blk blk + FIXED ( 40000 40000 ) N ;\nEND COMPONENTS\nEND DESIGN\n",
        encoding="utf-8",
    )

    layout, _ = merge.read_routed_def(
        str(tmp_path / "top.def"),
        [str(tmp_path / "tech.lef"), str(tmp_path / "blk.lef")],
        None,
        1000,
    )

    placed = {inst.cell.name: str(inst.trans) for inst in layout.top_cell().each_inst()}
    assert placed == {"blk": "r0 38000,37000"}

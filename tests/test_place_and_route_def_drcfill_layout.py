"""The routed-DEF ``SHAPE DRCFILL`` scan reads every line layout of a DEF
alike (issue #12038)."""

from __future__ import annotations

import pytest

from klayout_tools.place_and_route_def_drcfill import scan_def_drcfill

kdb = pytest.importorskip("klayout.db")

#: Both wiring sections in the DEF's own order, one DRCFILL item each.
_BOTH_SECTIONS = """\
VERSION 5.8 ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
SPECIALNETS 1 ;
- VPWR
  + ROUTED M2 20 + SHAPE DRCFILL ( 0 0 ) ( 1000 0 ) ;
END SPECIALNETS
NETS 1 ;
- n1
  + ROUTED M3 ( 0 -200 ) ( 0 0 ) + SHAPE DRCFILL ;
END NETS
END DESIGN
"""


@pytest.mark.parametrize(
    "relayout",
    [
        lambda text: text.replace(";\nEND SPECIALNETS\n", "; END SPECIALNETS\n"),
        lambda text: text.replace(";\nEND NETS\n", "; END NETS\n"),
        lambda text: " ".join(text.split()),
    ],
    ids=["inline-specialnets-end", "inline-nets-end", "one-line"],
)
def test_section_counts_do_not_depend_on_the_line_layout(tmp_path, relayout):
    # Issue #12038: an inline `END SPECIALNETS` ran that section on into
    # `NETS`, counting its items twice.
    path = tmp_path / "layout.def"
    assert relayout(_BOTH_SECTIONS) != _BOTH_SECTIONS
    path.write_text(relayout(_BOTH_SECTIONS), encoding="utf-8")
    report = scan_def_drcfill(
        kdb, def_path=str(path), dbu_um=0.001, lef_layer_widths_dbu={"M3": 28}
    )
    assert report["specialnets_segments"] == 1
    assert report["nets_segments"] == 1
    assert report["unresolved"] == 0

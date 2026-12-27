"""Live check of the tap-gap arithmetic against a real ``tapcell`` (#10883).

The pure tests derive their numbers from the same formula as the module, so
only the engine can show the formula is right. This reads the placed tap and
endcap cells back and groups them into rows by *bounding box*. Interior rows
are staggered by half the pitch and every other row is flipped (``MX``), with
its instance origin on the top edge: grouping by origin merges a flipped row
with the row above it and reads half the pitch.

With an end-cap master the widest free span in any row is the gap. Without
one (sky130hd) a staggered row also starts with a span as wide as the pitch.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from itertools import pairwise

import pytest

from klayout_tools.place_and_route_cell_libraries import _tapcell_masters
from klayout_tools.place_and_route_tap_gap import tap_gap_risk
from test_place_and_route import _find_real_pnr_variant
from test_place_and_route_tap_gap import _power
from test_post_route_sta import _LIVE_ONLY

_PROBE = """\
read_lef {lib}/techlef/{cell_library}__nom.tlef
read_lef {lib}/lef/{cell_library}.lef
read_verilog top.v
link_design top
initialize_floorplan -die_area {{0 0 110 110}} -core_area {{5 5 105 105}} -site {site}
tapcell -distance {distance_um} -tapcell_master {tap} {endcap_option}
set block [ord::get_db_block]
puts "DBU [$block getDbUnitsPerMicron]"
foreach row [$block getRows] {{
  set box [$row getBBox]
  puts "ROW [$box yMin] [$box xMin] [$box xMax]"
}}
foreach inst [$block getInsts] {{
  set box [$inst getBBox]
  puts "INST [[$inst getMaster] getName] [$box yMin] [$box xMin] [$box xMax]"
}}
"""


def _assert_engine_matches(tmp_path, cell_library, site, distance_um):
    """Run ``tapcell`` and compare its rows with :func:`tap_gap_risk`."""
    variant = _find_real_pnr_variant(cell_library)
    if variant is None:
        pytest.skip("no real install ships this standard-cell library")
    root, name = variant
    lib = os.path.join(root, name, "libs.ref", cell_library)
    tap, endcap, _table_distance = _tapcell_masters(cell_library)
    risk = tap_gap_risk(
        cell_library,
        None,
        _power(cell_library, tapcell={"distance_um": distance_um}),
        os.path.join(lib, "lef", f"{cell_library}.lef"),
        os.path.join(lib, "techlef", f"{cell_library}__nom.tlef"),
    )
    assert risk is not None, "pick a distance that leaves an over-wide master"

    (tmp_path / "top.v").write_text(
        "module top (input a, output y);\n  assign y = a;\nendmodule\n"
    )
    (tmp_path / "probe.tcl").write_text(
        _PROBE.format(
            lib=lib,
            cell_library=cell_library,
            site=site,
            distance_um=distance_um,
            tap=tap,
            endcap_option=f"-endcap_master {endcap}" if endcap else "",
        )
    )
    output = subprocess.run(
        ["openroad", "-no_init", "-exit", "probe.tcl"],
        cwd=tmp_path,
        env={**os.environ, "PDK_ROOT": root},
        capture_output=True,
        text=True,
        timeout=600,
        check=True,
    ).stdout

    rows: dict[int, tuple[int, int]] = {}
    cells: dict[int, list[tuple[int, int, str]]] = {}
    dbu_per_um = 0
    for line in output.splitlines():
        kind, *fields = line.split() or [""]
        if kind == "DBU":
            dbu_per_um = int(fields[0])
        elif kind == "ROW":
            rows[int(fields[0])] = (int(fields[1]), int(fields[2]))
        elif kind == "INST":
            master, y, x_min, x_max = fields
            cells.setdefault(int(y), []).append((int(x_min), int(x_max), master))
    assert len(rows) > 2, output

    edge_rows = {min(rows), max(rows)}
    pitches: set[int] = set()
    widest_between = widest_row_end = 0
    for y, (row_min, row_max) in rows.items():
        placed = sorted(cells[y])
        taps = [x_min for x_min, _x_max, master in placed if master == tap]
        assert taps, f"row at {y} has no tap cell"
        if y not in edge_rows:
            pitches.update(right - left for left, right in pairwise(taps))
        widest_between = max(
            widest_between, *(b[0] - a[1] for a, b in pairwise(placed))
        )
        widest_row_end = max(
            widest_row_end, placed[0][0] - row_min, row_max - placed[-1][1]
        )

    assert {pitch / dbu_per_um for pitch in pitches} == {risk.pitch_um}
    assert widest_between / dbu_per_um == risk.gap_um
    assert widest_row_end / dbu_per_um == (0 if endcap else risk.pitch_um)


@_LIVE_ONLY
def test_live_sky130_tapcell_matches_the_derived_gap(tmp_path):
    """In the ``post-route-sta-live`` lane. Catches a factor-of-two error in
    the pitch; sky130's one-site tap cannot separate tap widths from sites."""
    _assert_engine_matches(tmp_path, "sky130_fd_sc_hd", "unithd", 5)


@pytest.mark.skipif(
    shutil.which("openroad") is None
    or os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1",
    reason="needs openroad on PATH and KLT_SKIP_OPENROAD_TESTS unset",
)
def test_live_gf180mcu_tapcell_matches_the_derived_gap(tmp_path):
    """The two-site ``filltie`` at ``-distance 15``: 29.12 um in tap widths,
    where the site grid would give 29.68 um."""
    _assert_engine_matches(
        tmp_path, "gf180mcu_fd_sc_mcu9t5v0", "GF018hv5v_green_sc9", 15
    )

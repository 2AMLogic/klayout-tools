"""The Liberty load of the ``place`` and ``cts`` sessions under
``pdk.repair_corners``, on either OpenSTA command set (issue #12392).

OpenROAD 26Q4 builds have no ``define_corners`` and no ``read_liberty
-corner``. The script chooses at run time, so these read both branches and run
the block under ``tclsh``; no live engine is needed.
"""

from __future__ import annotations

import pytest

from helpers.sweep_load_fixtures import (
    COMMAND_SETS,
    executed_loads,
    load_branches,
    repair_loads,
)
from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import _write_macro_lef, _write_macro_lib
from test_place_and_route_repair_corners import (
    SS,
    TT,
    _env,
    _lib,
    _macro,
    _pdk,
    _scripts,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.parametrize("command_set", sorted(COMMAND_SETS))
def test_repair_load_runs_the_commands_the_engine_has(
    tmp_path, monkeypatch, command_set
):
    """Issue #12392: a build without `define_corners` calls neither it nor
    `read_liberty -corner`, and makes `pdk.corner` the current scene (it would
    otherwise be the last one defined)."""
    run_place_and_route(_env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS])))
    tt, ss = _lib(tmp_path, TT), _lib(tmp_path, SS)
    expected = {
        "define_corners": [
            ("define_corners", TT, SS),
            ("read_liberty", "-corner", TT, tt),
            ("read_liberty", "-corner", SS, ss),
        ],
        "define_scene": [
            ("read_liberty", tt),
            ("read_liberty", ss),
            ("define_scene", TT, "-liberty", tt),
            ("define_scene", SS, "-liberty", ss),
            ("set_scene", TT),
        ],
    }
    scripts = _scripts(tmp_path)
    monkeypatch.undo()  # the stubbed `subprocess.run` would take `tclsh` too

    for name in ("pnr_gcd_place.tcl", "pnr_gcd_cts.tcl"):
        assert executed_loads(scripts[name], command_set) == expected[command_set]


def test_each_corner_reads_its_own_macro_liberty(tmp_path, monkeypatch):
    """A macro with a deck per corner beside one whose deck both share."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lef(tmp_path / "shared_block.lef", "shared_block")
    for name in ("analog_tt.lib", "analog_other.lib"):
        _write_macro_lib(tmp_path / name)
    _write_macro_lib(tmp_path / "shared.lib", "shared_block")
    shared = {
        **_macro({"default": "shared.lib"}),
        "instance": "u_shared",
        "lef": "shared_block.lef",
        "x_um": 30.0,
    }
    request_path = _env(
        tmp_path,
        monkeypatch,
        macros=[_macro({TT: "analog_tt.lib", "default": "analog_other.lib"}), shared],
        pdk=_pdk(repair_corners=[SS], sweep_corners=[]),
    )
    run_place_and_route(request_path)
    expected = repair_loads(
        {
            corner: [
                _lib(tmp_path, corner),
                str(tmp_path / own),
                str(tmp_path / "shared.lib"),
            ]
            for corner, own in ((TT, "analog_tt.lib"), (SS, "analog_other.lib"))
        }
    )
    for name in ("pnr_gcd_place.tcl", "pnr_gcd_cts.tcl"):
        assert load_branches(_scripts(tmp_path)[name]) == expected, name


def test_each_corner_reads_its_own_pad_liberty(tmp_path, monkeypatch):
    """`pdk.io_library` beside `pdk.repair_corners`: each repair corner binds
    its own pad deck on both command sets."""
    request_path = _env(
        tmp_path,
        monkeypatch,
        pdk=_pdk(repair_corners=[SS], sweep_corners=[], io_library={"name": "pads"}),
    )
    pads = tmp_path / "install" / "sky130A" / "libs.ref" / "pads"
    (pads / "lef").mkdir(parents=True)
    (pads / "lef" / "pads.lef").write_text("MACRO p\n CLASS PAD ;\nEND p\n")
    (pads / "lib").mkdir()
    decks = {corner: pads / "lib" / f"pads__{corner}.lib" for corner in (TT, SS)}
    for deck in decks.values():
        deck.write_text("library (pads) { cell (p) {} }")

    run_place_and_route(request_path)

    expected = repair_loads(
        {corner: [_lib(tmp_path, corner), str(decks[corner])] for corner in decks}
    )
    for name in ("pnr_gcd_place.tcl", "pnr_gcd_cts.tcl"):
        assert load_branches(_scripts(tmp_path)[name]) == expected, name

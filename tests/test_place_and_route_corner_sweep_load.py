"""The post-route corner sweep loads Liberty on either OpenSTA command set
(issue #12383).

OpenROAD 26Q4 builds have no ``define_corners`` and no ``read_liberty
-corner``; their corners are bound with ``define_scene`` after the decks are
read. The script's load block chooses at run time, so these run it under
``tclsh`` with each command set and compare what it calls. A deck bound to the
wrong corner fails. The real-engine check, on whichever build is installed, is
``tests/test_place_and_route_corner_sweep_macro_lib_live.py``.
"""

from __future__ import annotations

import pytest

from helpers.sweep_load_fixtures import COMMAND_SETS, executed_loads
from klayout_tools import place_and_route_sta as pnr_sta

_TT, _SS = "tt_025C_1v80", "ss_100C_1v60"

#: A macro keyed per corner and a `default` one both corners share. One path
#: needs Tcl quoting, inside `define_scene`'s list too.
_MACRO_LIBS = [
    ("analog_block", {_TT: "/libs/a tt.lib", _SS: "/libs/a_ss.lib"}),
    ("sram_8x8", {"default": "/libs/sram.lib"}),
]

_DECKS = {
    _TT: ["/pdk/std_tt.lib", "/libs/a tt.lib", "/libs/sram.lib"],
    _SS: ["/pdk/std_ss.lib", "/libs/a_ss.lib", "/libs/sram.lib"],
}


def _expected_loads(command_set: str, corners: list[str]) -> list[tuple[str, ...]]:
    if command_set == "define_corners":
        return [
            ("define_corners", *corners),
            *(
                ("read_liberty", "-corner", corner, path)
                for corner in corners
                for path in _DECKS[corner]
            ),
        ]
    # Every deck read once, then each corner bound to its own.
    reads = dict.fromkeys(path for corner in corners for path in _DECKS[corner])
    return [
        *(("read_liberty", path) for path in reads),
        *(("define_scene", corner, "-liberty", *_DECKS[corner]) for corner in corners),
    ]


@pytest.mark.parametrize("corners", [[_TT, _SS], [_SS]], ids=["two", "one"])
@pytest.mark.parametrize("command_set", sorted(COMMAND_SETS))
def test_load_block_runs_the_commands_the_engine_has(command_set, corners):
    """`define_corners` picks the branch: a build with it and `define_scene`
    too still loads with `-corner`, and one without it calls neither."""
    lines = pnr_sta._corner_sweep_script_lines(
        checkpoint_in="/tmp/x.odb",
        corners=[{"name": name, "path": _DECKS[name][0]} for name in corners],
        io_spec={"layer_h": "met3", "layer_v": "met2"},
        clock_port="clk",
        clock_period_ns=1.1,
        macros=[
            {"instance": f"u_{cell}", "cell_name": cell, "lef": None, "lib": lib}
            for cell, lib in _MACRO_LIBS
        ],
    )

    assert executed_loads(lines, command_set) == _expected_loads(command_set, corners)


def test_a_corner_named_default_is_bound_last():
    """OpenSTA deletes a lone scene named "default" when the next one is
    defined (measured on 26Q4-4490: that corner's violations went missing)."""
    lines = pnr_sta._corner_sweep_script_lines(
        checkpoint_in="/tmp/x.odb",
        corners=[
            {"name": name, "path": f"/pdk/{name}.lib"} for name in ("default", _SS)
        ],
        io_spec={"layer_h": "met3", "layer_v": "met2"},
    )

    loads = executed_loads(lines, "define_scene")

    assert [call[1] for call in loads if call[0] == "define_scene"] == [_SS, "default"]


@pytest.mark.parametrize("command_set", sorted(COMMAND_SETS))
def test_io_library_decks_are_bound_to_their_own_corner(command_set):
    """The I/O Liberty resolved for a corner loads with that corner (issue
    #12387), whichever branch the engine takes."""
    lines = pnr_sta._corner_sweep_script_lines(
        checkpoint_in="/tmp/x.odb",
        corners=[
            {
                "name": name,
                "path": f"/pdk/{name}.lib",
                "io_liberties": [f"/pads/{name}.lib"],
            }
            for name in (_TT, _SS)
        ],
        io_spec={"layer_h": "met3", "layer_v": "met2"},
    )

    loads = executed_loads(lines, command_set)

    for name in (_TT, _SS):
        decks = [f"/pdk/{name}.lib", f"/pads/{name}.lib"]
        if command_set == "define_corners":
            bound = [c[-1] for c in loads if c[:3] == ("read_liberty", "-corner", name)]
        else:
            (scene,) = [c for c in loads if c[:2] == ("define_scene", name)]
            bound = list(scene[3:])
            assert all(("read_liberty", path) in loads for path in decks)
        assert bound == decks

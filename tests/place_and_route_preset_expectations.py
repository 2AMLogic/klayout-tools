"""Independently transcribed expectations for ``request.power.preset``
(issue #2123) -- the straps, via-stack tuning, target library and source
citation every shipped preset must resolve to.

Split out of ``tests/test_place_and_route.py`` to keep that file under its
per-file size-ratchet ceiling (scripts/README.md, "per-file size ratchet");
that module re-imports the four public names so existing ``from
test_place_and_route import _EXPECTED_PRESET_STRAPS`` callers resolve
unchanged. This module imports nothing from ``klayout_tools`` -- that is the
point: these literals are transcribed from the cited platform configs, never
read back out of ``_PDN_PRESETS``.
"""

# --------------------------------------------------------------------------- #
# `request.power.preset` -- platform-default PDN recipes (issue #2123).
#
# Each preset is this repo's own transcription of a real ORFS PDN config, so
# the expectations below are spelled out literally from those files rather
# than read back out of `_PDN_PRESETS` (which would only assert the table
# equals itself). Sources, all `The-OpenROAD-Project/OpenROAD-flow-scripts`
# @ `95ebc50a258390f4c7896e5f04db743f62279c2d`:
#
#   gf180mcu_7t_6M -> flow/platforms/gf180/openROAD/pdn/
#                     pdn_grid_strategy_7t_6M.cfg
#   gf180mcu_9t_6M -> flow/platforms/gf180/openROAD/pdn/
#                     pdn_grid_strategy_9t_6M.cfg
#   sky130hd       -> flow/platforms/sky130hd/pdn.tcl
#
# `sg13g2` (issue #2447) is the exception: IHP-Open-PDK ships no ORFS
# platform, so that recipe is transcribed from IHP's own LibreLane config
# (`libs.tech/librelane/{,sg13g2_stdcell/}config.tcl` @ IHP-Open-PDK
# v0.3.0) instead -- and one of its numbers, the `Metal1` rail pitch, is
# not a transcription at all but this repo's own derivation (see
# `_EXPECTED_PRESET_STRAPS` below and the entry's own `source` string).
# `sg13cmos5l` (issue #11310) is the same shape from IHP-Open-PDK v.0.4.0.
# --------------------------------------------------------------------------- #

#: The `standard cell grid` straps each named preset must resolve to, keyed
#: by preset name -- transcribed here a second time, straight from the cited
#: config, so a typo in `_PDN_PRESETS` fails rather than round-trips.
_EXPECTED_PRESET_STRAPS: dict[str, list[dict[str, object]]] = {
    # Issue #4494: ORFS `grid_strategy-M1-M2-M5-M6.tcl` M1/M2 rails verbatim;
    # M5/M6 deviate (M5 0.216 wide for the tech LEF's wide-V4 rule; pitches,
    # offsets and spacings on the deck's 24/32 nm edge grids).
    "asap7sc7p5t": [
        {
            "layer": "M1",
            "width_um": 0.018,
            "pitch_um": 0.54,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "M2",
            "width_um": 0.018,
            "pitch_um": 0.54,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "M5",
            "width_um": 0.216,
            "pitch_um": 5.4,
            "offset_um": 0.312,
            "spacing_um": 0.312,
            "followpins": False,
            "extend_to_boundary": False,
        },
        {
            "layer": "M6",
            "width_um": 0.288,
            "pitch_um": 5.376,
            "offset_um": 0.344,
            "spacing_um": 0.096,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "gf180mcu_7t_6M": [
        # add_pdn_stripe -grid {block} -layer {Metal1} -width {0.600}
        #     -pitch {3.92} -offset {0} -followpins
        {
            "layer": "Metal1",
            "width_um": 0.6,
            "pitch_um": 3.92,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {block} -layer {Metal4} -width {4.480}
        #     -spacing {0.56} -pitch {44.8} -offset {22.4}
        {
            "layer": "Metal4",
            "width_um": 4.48,
            "pitch_um": 44.8,
            "offset_um": 22.4,
            "spacing_um": 0.56,
            "followpins": False,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {block} -layer {Metal5} -width {4.480}
        #     -pitch {89.6} -offset {44.8}
        {
            "layer": "Metal5",
            "width_um": 4.48,
            "pitch_um": 89.6,
            "offset_um": 44.8,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "gf180mcu_9t_6M": [
        # The 9t config differs from the 7t one above in exactly one place:
        # the taller row's own Metal1 rail width/pitch.
        {
            "layer": "Metal1",
            "width_um": 0.9,
            "pitch_um": 5.04,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "Metal4",
            "width_um": 4.48,
            "pitch_um": 44.8,
            "offset_um": 22.4,
            "spacing_um": 0.56,
            "followpins": False,
            "extend_to_boundary": False,
        },
        {
            "layer": "Metal5",
            "width_um": 4.48,
            "pitch_um": 89.6,
            "offset_um": 44.8,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "sg13g2": [
        # set ::env(PDN_RAIL_LAYER) Metal1 / PDN_RAIL_OFFSET 0, plus
        # sg13g2_stdcell/config.tcl's own PDN_RAIL_WIDTH 0.44. The pitch is
        # the one derived number in this recipe -- LibreLane states none
        # (`-followpins` places off the rows), so it is 2x the 3.78 um
        # `CoreSite` row height, i.e. one VDD/VSS rail pair.
        {
            "layer": "Metal1",
            "width_um": 0.44,
            "pitch_um": 7.56,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        # set ::env(PDN_VERTICAL_LAYER) TopMetal1 / PDN_VWIDTH 2.2 /
        # PDN_VSPACING 4.0 / PDN_VPITCH 75.6 / PDN_VOFFSET 13.6
        {
            "layer": "TopMetal1",
            "width_um": 2.2,
            "pitch_um": 75.6,
            "offset_um": 13.6,
            "spacing_um": 4.0,
            "followpins": False,
            "extend_to_boundary": False,
        },
        # set ::env(PDN_HORIZONTAL_LAYER) TopMetal2 / PDN_HWIDTH 2.2 /
        # PDN_HSPACING 4.0 / PDN_HPITCH 75.6 / PDN_HOFFSET 13.6
        {
            "layer": "TopMetal2",
            "width_um": 2.2,
            "pitch_um": 75.6,
            "offset_um": 13.6,
            "spacing_um": 4.0,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    # IHP-Open-PDK v.0.4.0 ihp-sg13cmos5l/libs.tech/librelane/config.tcl:
    # set ::env(FP_PDN_RAIL_LAYER) Metal1 / FP_PDN_RAIL_OFFSET 0, plus
    # sg13cmos5l_stdcell/config.tcl's FP_PDN_RAIL_WIDTH 0.44; pitch derived
    # as for sg13g2 (same 0.48 x 3.78 um CoreSite).
    "sg13cmos5l": [
        {
            "layer": "Metal1",
            "width_um": 0.44,
            "pitch_um": 7.56,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        # set ::env(FP_PDN_VERTICAL_LAYER) Metal4 / FP_PDN_VWIDTH 1.0 /
        # FP_PDN_VSPACING 2.0 / FP_PDN_VPITCH 50.0 / FP_PDN_VOFFSET 10.0
        {
            "layer": "Metal4",
            "width_um": 1.0,
            "pitch_um": 50.0,
            "offset_um": 10.0,
            "spacing_um": 2.0,
            "followpins": False,
            "extend_to_boundary": False,
        },
        # set ::env(FP_PDN_HORIZONTAL_LAYER) TopMetal1 / FP_PDN_HWIDTH 2.0 /
        # FP_PDN_HSPACING 4.0 / FP_PDN_HPITCH 50.0 / FP_PDN_HOFFSET 10.0
        {
            "layer": "TopMetal1",
            "width_um": 2.0,
            "pitch_um": 50.0,
            "offset_um": 10.0,
            "spacing_um": 4.0,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "sky130hd": [
        # add_pdn_stripe -grid {grid} -layer {met1} -width {0.48}
        #     -pitch {5.44} -offset {0} -followpins
        {
            "layer": "met1",
            "width_um": 0.48,
            "pitch_um": 5.44,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {grid} -layer {met4} -width {1.600}
        #     -pitch {27.140} -offset {13.570}
        {
            "layer": "met4",
            "width_um": 1.6,
            "pitch_um": 27.14,
            "offset_um": 13.57,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {grid} -layer {met5} -width {1.600}
        #     -pitch {27.200} -offset {13.600}
        {
            "layer": "met5",
            "width_um": 1.6,
            "pitch_um": 27.2,
            "offset_um": 13.6,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
}

#: The via-stack tuning each preset must resolve to. The 9t gf180mcu config
#: carries `add_pdn_connect -grid {block} -layers {Metal1 Metal4}
#: -max_columns {5} -ongrid {Metal2 Metal3 Metal4} -split_cuts {Metal3
#: 0.128}` plus a bare `{Metal4 Metal5}` pair; both gf180mcu presets drop
#: the `-split_cuts` (issue #4301: DRC-dirty vias under `klt drc --deck
#: gf180mcu`). sky130hd's `pdn.tcl` carries two bare pairs and therefore no
#: tuning at all, and IHP's LibreLane config names no via-stack tuning for
#: `sg13g2` or `sg13cmos5l` either.
_GF180MCU_9T_PRESET_CONNECTS = [
    {
        "layers": ["Metal1", "Metal4"],
        "max_columns": 5,
        "ongrid": ["Metal2", "Metal3", "Metal4"],
        "split_cuts": None,
    }
]
_GF180MCU_7T_PRESET_CONNECTS = _GF180MCU_9T_PRESET_CONNECTS
_EXPECTED_PRESET_CONNECTS: dict[str, list[dict[str, object]]] = {
    "asap7sc7p5t": [
        {
            "layers": ["M2", "M5"],
            "max_columns": 1,
            "ongrid": ["M3", "M4"],
            "split_cuts": None,
        },
        {"layers": ["M5", "M6"], "max_columns": 1, "ongrid": None, "split_cuts": None},
    ],
    "gf180mcu_7t_6M": _GF180MCU_7T_PRESET_CONNECTS,
    "gf180mcu_9t_6M": _GF180MCU_9T_PRESET_CONNECTS,
    "sg13cmos5l": [],
    "sg13g2": [],
    "sky130hd": [],
}

#: Every preset's own target standard-cell library.
_PRESET_CELL_LIBRARIES = {
    "asap7sc7p5t": "asap7sc7p5t_28",
    "gf180mcu_7t_6M": "gf180mcu_fd_sc_mcu7t5v0",
    "gf180mcu_9t_6M": "gf180mcu_fd_sc_mcu9t5v0",
    "sg13cmos5l": "sg13cmos5l_stdcell",
    "sg13g2": "sg13g2_stdcell",
    "sky130hd": "sky130_fd_sc_hd",
}

#: The provenance prefix each preset's `source` string must carry: the ORFS
#: commit the three ORFS-derived recipes were read at, and IHP-Open-PDK's
#: own release tag for the two that have no ORFS platform to read.
_PRESET_SOURCE_PREFIXES = {
    "asap7sc7p5t": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
    "gf180mcu_7t_6M": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
    "gf180mcu_9t_6M": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
    "sg13cmos5l": "IHP-Open-PDK@v.0.4.0:",
    "sg13g2": "IHP-Open-PDK@v0.3.0:",
    "sky130hd": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
}

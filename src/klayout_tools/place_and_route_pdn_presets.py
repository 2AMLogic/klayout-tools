"""Named per-platform PDN preset recipes for ``request.power.preset`` (issue
#2123) -- the data-only table :func:`klayout_tools.place_and_route_power_request.\
_resolve_pdn_preset` expands into ``straps``/``connects``.

Split out of ``place_and_route_request.py`` to keep that module under its
file-size ceiling; ``_PDN_PRESETS`` is re-exported from it (and from
:mod:`klayout_tools.place_and_route`) so existing imports resolve unchanged.
"""

from __future__ import annotations

from typing import Any

from .place_and_route_asap7 import RVT_LIBRARIES

#: Named, per-platform default PDN recipes selectable via
#: ``request.power.preset`` (issue #2123, follow-up to #2086/#2122). Same
#: "not derivable from the resolved PDK install itself, verified not
#: guessed" posture as :data:`_TAPCELL_CELLS`/:data:`_FILLER_CELLS`/
#: :data:`_ROUTING_LAYER_RANGE` above -- strap layers, widths, pitches and
#: via-stack tuning are a *platform* PDN decision, recorded in each
#: platform's own PDN config, not something a standard cell's LEF states.
#:
#: Why this table exists: before it, the only way to build a real PDN was
#: to transcribe a platform's ``pdn_grid_strategy_*.cfg``/``pdn.tcl`` field
#: for field into ``request.power.straps``/``.connects``. Issue #2086's
#: measured audit (:mod:`klayout_tools.place_and_route_power_audit`) now
#: *catches* a half-transcribed block (``power.placed.status`` becomes
#: ``"partial"`` and names the failed checks), but catching a silent
#: half-transcription after the fact is strictly worse than not needing the
#: transcription at all. Each entry below is this repo's own transcription
#: of the platform config, made once and cited, so a caller need not repeat
#: it. The resolved ``straps``/``connects`` then run through exactly the
#: same :func:`_validate_power` checks and are echoed in exactly the same
#: response fields an explicit request produces -- a preset is a shorthand,
#: never an opaque alternate code path.
#:
#: Values transcribed 2026-09-19 from ``The-OpenROAD-Project/
#: OpenROAD-flow-scripts`` @ ``95ebc50a258390f4c7896e5f04db743f62279c2d``
#: (the repo's own ``master`` head at that date):
#:
#: - ``"gf180mcu_7t_6M"`` -> ``flow/platforms/gf180/openROAD/pdn/
#:   pdn_grid_strategy_7t_6M.cfg`` (``gf180mcu_fd_sc_mcu7t5v0``; the file
#:   ``platforms/gf180/config.mk``'s own ``PDN_TCL ?= .../
#:   pdn_grid_strategy_$(TRACK_OPTION)_6M.cfg`` selects for
#:   ``TRACK_OPTION = 7t``), ``standard cell grid`` section verbatim::
#:
#:       add_pdn_stripe  -grid {block} -layer {Metal1} -width {0.600}
#:           -pitch {3.92} -offset {0} -followpins
#:       add_pdn_stripe  -grid {block} -layer {Metal4} -width {4.480}
#:           -spacing {0.56} -pitch {44.8} -offset {22.4}
#:       add_pdn_stripe  -grid {block} -layer {Metal5} -width {4.480}
#:           -pitch {89.6} -offset {44.8}
#:       add_pdn_connect -grid {block} -layers {Metal1 Metal4}
#:           -max_columns {5} -ongrid {Metal2 Metal3 Metal4}
#:           -split_cuts {Metal3 0.128}
#:       add_pdn_connect -grid {block} -layers {Metal4 Metal5}
#:
#:   (line-wrapped here only to fit this file's 88-column limit; the config
#:   itself writes each call on one line)
#:
#:   The preset deviates from that config in one place: it omits the
#:   ``-split_cuts {Metal3 0.128}`` (issue #4301, reporter-observed DRC-dirty
#:   vias under ``klt drc --deck gf180mcu``). ``"gf180mcu_9t_6M"`` omits it
#:   too: a measured gcd run with it had 2624 metal2/3/4.ongrid.1,
#:   via2/via3.ongrid.1 and via2/via3.width.1 hits.
#:
#: - ``"gf180mcu_9t_6M"`` -> the sibling ``pdn_grid_strategy_9t_6M.cfg``
#:   (``gf180mcu_fd_sc_mcu9t5v0``, the platform's own ``TRACK_OPTION ?= 9t``
#:   default). Byte-for-byte identical to the ``7t`` config above except its
#:   ``Metal1`` row rail, which is the taller row's own
#:   ``-width {0.900} -pitch {5.040}`` instead of ``{0.600}``/``{3.92}``.
#: - ``"sky130hd"`` -> ``flow/platforms/sky130hd/pdn.tcl``
#:   (``sky130_fd_sc_hd``), ``standard cell grid`` section verbatim::
#:
#:       add_pdn_stripe -grid {grid} -layer {met1} -width {0.48}
#:           -pitch {5.44} -offset {0} -followpins
#:       add_pdn_stripe -grid {grid} -layer {met4} -width {1.600}
#:           -pitch {27.140} -offset {13.570}
#:       add_pdn_stripe -grid {grid} -layer {met5} -width {1.600}
#:           -pitch {27.200} -offset {13.600}
#:       add_pdn_connect -grid {grid} -layers {met1 met4}
#:       add_pdn_connect -grid {grid} -layers {met4 met5}
#:
#:   Both of that file's ``add_pdn_connect`` lines carry no via-stack flags
#:   at all, so this entry's ``connects`` is deliberately empty rather than
#:   listing two all-``None`` entries: an unnamed pair already emits exactly
#:   the plain ``add_pdn_connect -grid {grid} -layers {lower upper}`` call
#:   the config itself has (see :func:`_pdn_connect_spec`), and the response
#:   still echoes one ``power.connects[]`` entry per consecutive pair
#:   regardless (:func:`_pdn_connects_applied`).
#:
#: ``"sg13g2"`` (issue #2447) is the one entry that is **not** from ORFS:
#: IHP-Open-PDK ships no ORFS platform at all, so its recipe comes from
#: IHP's own LibreLane platform config instead --
#: ``libs.tech/librelane/config.tcl`` @ IHP-Open-PDK v0.3.0, plus that
#: file's per-library sibling ``libs.tech/librelane/sg13g2_stdcell/
#: config.tcl`` for the rail width::
#:
#:       set ::env(PDN_RAIL_LAYER) Metal1         ;# PDN_RAIL_OFFSET 0
#:       set ::env(PDN_VERTICAL_LAYER) TopMetal1
#:       set ::env(PDN_HORIZONTAL_LAYER) TopMetal2
#:       set ::env(PDN_VWIDTH) 2.2   ;# VSPACING 4.0 VPITCH 75.6 VOFFSET 13.6
#:       set ::env(PDN_HWIDTH) 2.2   ;# HSPACING 4.0 HPITCH 75.6 HOFFSET 13.6
#:       set ::env(PDN_RAIL_WIDTH) 0.44           ;# sg13g2_stdcell/config.tcl
#:
#: Exactly one number in that entry is **not** a transcription, and its
#: ``source`` string says so rather than reading like the line-for-line
#: citations the other three carry: the ``Metal1`` rail's ``pitch_um``
#: (7.56). LibreLane states no rail pitch -- ``-followpins`` takes its
#: placement from the rows themselves -- so 7.56 is this repo's own
#: derivation, 2x the 3.78 um ``CoreSite`` row height (one VDD/VSS rail
#: pair). LibreLane names no via-stack tuning for this platform either, so
#: this entry's ``connects`` is empty for the same reason ``"sky130hd"``'s
#: is. The whole block was driven through a real ``openroad`` + real
#: IHP-Open-PDK v0.3.0 run under issue #2441 (as an explicit
#: ``power.straps`` request) before being shipped here as a preset.
#:
#: ``"sg13cmos5l"`` (issue #11310) is the second non-ORFS entry, from the
#: CMOS5L derivative's own LibreLane config at IHP-Open-PDK **v.0.4.0**
#: (release ``266cbed6``, the first release carrying ``ihp-sg13cmos5l/``):
#: ``libs.tech/librelane/config.tcl`` plus ``sg13cmos5l_stdcell/config.tcl``
#: for the rail width::
#:
#:       set ::env(FP_PDN_RAIL_LAYER) Metal1       ;# RAIL_OFFSET 0
#:       set ::env(FP_PDN_VERTICAL_LAYER) Metal4
#:       set ::env(FP_PDN_HORIZONTAL_LAYER) TopMetal1
#:       set ::env(FP_PDN_VWIDTH) 1.0   ;# VSPACING 2.0  VPITCH 50.0  VOFFSET 10.0
#:       set ::env(FP_PDN_HWIDTH) 2.0   ;# HSPACING 4.0  HPITCH 50.0  HOFFSET 10.0
#:       set ::env(FP_PDN_RAIL_WIDTH) 0.44          ;# sg13cmos5l_stdcell/config.tcl
#:
#: That file's own header states the stack it was written for -- ``# CMOS5L:
#: M1-M4-TM1 (no Metal5, no TopMetal2)`` -- so both straps stay inside the
#: five routing layers ``sg13cmos5l_tech.lef`` declares, where ``Metal4``
#: is ``DIRECTION VERTICAL`` and ``TopMetal1`` ``DIRECTION HORIZONTAL``,
#: matching their ``FP_PDN_{VERTICAL,HORIZONTAL}_LAYER`` roles. Every strap
#: number is a transcription except the ``Metal1`` rail's ``pitch_um``
#: (7.56), derived exactly as in ``"sg13g2"`` from the same 0.48 x 3.78 um
#: ``CoreSite``; ``connects`` is empty for the same reason as well.
#:
#: Deliberately **not** carried over from those configs, because this
#: module's PDN path does not emit the corresponding Tcl for *any* request,
#: preset or explicit:
#:
#: - the ``global connections``/``voltage domains`` sections -- this module
#:   builds those from :data:`_POWER_PIN_PATTERNS` plus the caller's own
#:   ``power_net``/``ground_net`` (so a preset leaves both fields alone, and
#:   they keep their ``"VDD"``/``"VSS"`` defaults -- the same net names all
#:   three configs use);
#: - ``define_pdn_grid``'s own ``-pins {Metal5}``/``-pins {met5}`` -- see
#:   :func:`_row_rail_lines`' own docstring for why promoting PG nets into
#:   the top-level DEF ``PINS``/Verilog port list is deliberately avoided
#:   here;
#: - ``pdn.tcl``'s ``macro grids`` section (``define_pdn_grid -macro``),
#:   which is this module's already-documented v1 exclusion (see the module
#:   docstring's own "Scope deliberately excluded" note).
#:
#: Each entry's ``cell_library`` is the standard-cell library the recipe was
#: written for; a preset naming a different library than ``request.pdk.cell_library``
#: is rejected by :func:`_resolve_pdn_preset` rather than handed to ``pdngen``,
#: where a ``Metal4`` strap on a sky130 stack would surface as an obscure engine
#: error (or, worse, an empty grid the audit then grades ``"partial"``).
_PDN_PRESETS: dict[str, dict[str, Any]] = {
    "gf180mcu_7t_6M": {
        "cell_library": "gf180mcu_fd_sc_mcu7t5v0",
        "source": (
            "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:"
            "flow/platforms/gf180/openROAD/pdn/pdn_grid_strategy_7t_6M.cfg"
        ),
        "straps": (
            {
                "layer": "Metal1",
                "width_um": 0.600,
                "pitch_um": 3.92,
                "offset_um": 0.0,
                "followpins": True,
            },
            {
                "layer": "Metal4",
                "width_um": 4.480,
                "pitch_um": 44.8,
                "offset_um": 22.4,
                "spacing_um": 0.56,
            },
            {
                "layer": "Metal5",
                "width_um": 4.480,
                "pitch_um": 89.6,
                "offset_um": 44.8,
            },
        ),
        "connects": (
            {
                "layers": ["Metal1", "Metal4"],
                "max_columns": 5,
                "ongrid": ["Metal2", "Metal3", "Metal4"],
                # Deliberate deviation from the ORFS cfg (issue #4301): its
                # `-split_cuts {Metal3 0.128}` produced negative CUTSPACING
                # via cells and metal2/3/4.ongrid.1, via2/via3.ongrid.1 and
                # via2/via3.width.1 hits under `klt drc --deck gf180mcu`.
                "split_cuts": None,
            },
        ),
    },
    "gf180mcu_9t_6M": {
        "cell_library": "gf180mcu_fd_sc_mcu9t5v0",
        "source": (
            "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:"
            "flow/platforms/gf180/openROAD/pdn/pdn_grid_strategy_9t_6M.cfg"
        ),
        "straps": (
            {
                "layer": "Metal1",
                "width_um": 0.900,
                "pitch_um": 5.040,
                "offset_um": 0.0,
                "followpins": True,
            },
            {
                "layer": "Metal4",
                "width_um": 4.480,
                "pitch_um": 44.8,
                "offset_um": 22.4,
                "spacing_um": 0.56,
            },
            {
                "layer": "Metal5",
                "width_um": 4.480,
                "pitch_um": 89.6,
                "offset_um": 44.8,
            },
        ),
        "connects": (
            {
                "layers": ["Metal1", "Metal4"],
                "max_columns": 5,
                "ongrid": ["Metal2", "Metal3", "Metal4"],
                # Same deliberate deviation as the 7t preset (issue #4301):
                # measured on a routed gcd, the ORFS `-split_cuts` left 2624
                # ongrid/width hits under `klt drc --deck gf180mcu`.
                "split_cuts": None,
            },
        ),
    },
    "asap7sc7p5t": {
        "cell_library": "asap7sc7p5t_28",
        "also_cell_libraries": RVT_LIBRARIES,
        "source": (
            "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:"
            "flow/platforms/asap7/openRoad/pdn/grid_strategy-M1-M2-M5-M6.tcl "
            "(M1/M2 followpins rails verbatim; M5/M6 deliberately deviate, "
            "issue #4494)"
        ),
        "straps": (
            {
                "layer": "M1",
                "width_um": 0.018,
                "pitch_um": 0.54,
                "offset_um": 0.0,
                "followpins": True,
            },
            {
                "layer": "M2",
                "width_um": 0.018,
                "pitch_um": 0.54,
                "offset_um": 0.0,
                "followpins": True,
            },
            # ORFS: M5 w 0.12 / p 5.4 / off 0.300, M6 w 0.288 / p 5.4 / off
            # 0.513. The packaged deck's V4.M5.AUX.2 wants a V4 exactly as
            # wide as M5, and the tech LEF only ships a wide V4 bar for an M5
            # strap of width 0.216 (VIARULE M5_M4widePWR0p864), so M5 is 0.216
            # wide. pdngen measures offsets from the snapped core origin.
            # The first M5 edge is core_x + 312 - 108 nm (24 nm grid).
            # The first M6 edge is core_y + 344 - 144 nm (32 nm grid).
            {
                "layer": "M5",
                "width_um": 0.216,
                "pitch_um": 5.4,
                "offset_um": 0.312,
                "spacing_um": 0.312,
            },
            {
                "layer": "M6",
                "width_um": 0.288,
                "pitch_um": 5.376,
                "offset_um": 0.344,
                "spacing_um": 0.096,
            },
        ),
        "connects": (
            {
                # Snaps the M3/M4 stub of the M2 -> M5 stack onto the tracks
                # (clears M4.AUX.1 / M4.AUX.2 / M4.W.3); one column keeps the
                # M5 -> M6 cuts inside the straps (V5.M5.EN.1 / V5.M6.EN.2).
                "layers": ["M2", "M5"],
                "max_columns": 1,
                "ongrid": ["M3", "M4"],
                "split_cuts": None,
            },
            {
                "layers": ["M5", "M6"],
                "max_columns": 1,
                "ongrid": None,
                "split_cuts": None,
            },
        ),
    },
    "sg13g2": {
        "cell_library": "sg13g2_stdcell",
        "source": (
            "IHP-Open-PDK@v0.3.0:libs.tech/librelane/config.tcl (+ "
            "libs.tech/librelane/sg13g2_stdcell/config.tcl for "
            "PDN_RAIL_WIDTH); the Metal1 rail's pitch of 7.56 is NOT from "
            "that config -- it is this repo's own derivation, 2x the 3.78 "
            "um CoreSite row height (one VDD/VSS rail pair), since "
            "-followpins takes its placement from the rows themselves"
        ),
        "straps": (
            {
                "layer": "Metal1",
                "width_um": 0.44,
                "pitch_um": 7.56,
                "offset_um": 0.0,
                "followpins": True,
            },
            {
                "layer": "TopMetal1",
                "width_um": 2.2,
                "pitch_um": 75.6,
                "offset_um": 13.6,
                "spacing_um": 4.0,
            },
            {
                "layer": "TopMetal2",
                "width_um": 2.2,
                "pitch_um": 75.6,
                "offset_um": 13.6,
                "spacing_um": 4.0,
            },
        ),
        "connects": (),
    },
    "sg13cmos5l": {
        "cell_library": "sg13cmos5l_stdcell",
        "source": (
            "IHP-Open-PDK@v.0.4.0:libs.tech/librelane/config.tcl (+ "
            "libs.tech/librelane/sg13cmos5l_stdcell/config.tcl for "
            "FP_PDN_RAIL_WIDTH); the Metal1 rail's pitch of 7.56 is NOT "
            "from that config -- it is this repo's own derivation, 2x the "
            "3.78 um CoreSite row height (one VDD/VSS rail pair), since "
            "-followpins takes its placement from the rows themselves"
        ),
        "straps": (
            {
                "layer": "Metal1",
                "width_um": 0.44,
                "pitch_um": 7.56,
                "offset_um": 0.0,
                "followpins": True,
            },
            {
                "layer": "Metal4",
                "width_um": 1.0,
                "pitch_um": 50.0,
                "offset_um": 10.0,
                "spacing_um": 2.0,
            },
            {
                "layer": "TopMetal1",
                "width_um": 2.0,
                "pitch_um": 50.0,
                "offset_um": 10.0,
                "spacing_um": 4.0,
            },
        ),
        "connects": (),
    },
    "sky130hd": {
        "cell_library": "sky130_fd_sc_hd",
        "source": (
            "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:"
            "flow/platforms/sky130hd/pdn.tcl"
        ),
        "straps": (
            {
                "layer": "met1",
                "width_um": 0.48,
                "pitch_um": 5.44,
                "offset_um": 0.0,
                "followpins": True,
            },
            {
                "layer": "met4",
                "width_um": 1.600,
                "pitch_um": 27.140,
                "offset_um": 13.570,
            },
            {
                "layer": "met5",
                "width_um": 1.600,
                "pitch_um": 27.200,
                "offset_um": 13.600,
            },
        ),
        "connects": (),
    },
}

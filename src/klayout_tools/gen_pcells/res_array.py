"""``res_array`` reference generator PCell for ``klt gen`` (issue #1698).

Split out of ``gen.py`` as one of ten per-family ``_build_<family>_pcell()``
factories relocated into this package -- see ``gen_pcells/__init__.py`` for
the package-level rationale. The PCell class defined here delegates its
actual geometry to :func:`~klayout_tools.gen._res_array_layout`, which stays
in ``gen.py`` alongside the other per-family layout/geometry helpers (this
submodule only imports it, never the reverse).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

from ..gen_npc import declare_npc_params
from ._common_params import declare_cut_and_metal_params, declare_dummy_marker_params
from ._res_array_attrs import _ResArrayAttrs, declare_res_flavor_params


def _series_joint_boxes(info: dict, series: bool) -> list:
    """Absolute-um boxes of the ``series=true`` joint jumpers (none otherwise)."""
    return [j["box_um"] for j in info["jumpers"]] if series else []


def _layout_info(pcell: _ResArrayAttrs, dbu: float) -> dict[str, Any]:
    """Lay out one serpentine body for multiple runs, or a straight unit array."""
    if pcell.runs > 1:
        from klayout_tools.gen_res_serpentine import _res_serpentine_layout

        return _res_serpentine_layout(
            pcell.length_um,
            pcell.width_um,
            pcell.spacing_um,
            pcell.runs,
            (pcell.end_contact_w_um, pcell.end_contact_h_um),
            pcell.res_head_len_um,
            pcell.res_run_grid_um or dbu,
            pcell.res_poly_min_space_um,
        )
    from klayout_tools.gen import _res_array_layout

    return _res_array_layout(
        pcell.length_um,
        pcell.width_um,
        pcell.spacing_um,
        pcell.num,
        pcell.dummy,
        pcell.rows,
        pcell.metal_res_via_min_w_um,
        pcell.metal_res_via_enclosure_min_um,
        pcell.metal_res_via_space_min_um,
        pcell.end_contact_w_um,
        pcell.end_contact_h_um,
        pcell.res_contact_space_um,
        pcell.res_head_len_um,
        pcell.res_poly_heads_only,
        pcell.metal_res_landing_min_um,
        pcell.metal_res_landing_grid_um,
        dbu_um=dbu,
    )


def _build_res_array_pcell() -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build the ``res_array`` reference generator's PCell -- a resistor array.

    Defined inside a function (not at module scope) so importing
    ``klayout_tools.gen`` doesn't pay ``klayout.db``'s load cost until a
    caller actually runs a generator -- the same lazy-import discipline
    ``layers.py``/``render.py`` use for the same reason. See
    :func:`_build_pcell_classes`, the thin composer that merges every
    per-family factory's single-entry dict together.
    """
    import klayout.db as kdb

    from klayout_tools.gen import (
        _DEFAULT_RES_FLAVOR,
        _MAX_RES_FLAVOR_LAYERS,
        _clamp_cut_boxes,
        _draw_pcell_npc,
        _insert_boxes,
    )
    from klayout_tools.gen_res_head import _res_flavor_mask_boxes_um

    class _ResArrayPCell(_ResArrayAttrs, kdb.PCellDeclarationHelper):
        """Unit resistor/capacitor array (spike section 4's family 2): a row
        of ``num`` matched unit elements (see :func:`_res_unit_layout`) with
        ``dummy`` dummy elements at each end, per the
        ``kb/entries/sky130-bandgap-reference.json`` resistor-array idiom."""

        def __init__(self) -> None:
            super().__init__()
            self.param(
                "length_um",
                self.TypeDouble,
                "Unit resistor body length (um)",
                default=2.0,
            )
            self.param(
                "width_um", self.TypeDouble, "Unit resistor width (um)", default=0.42
            )
            self.param(
                "spacing_um",
                self.TypeDouble,
                "Spacing between unit resistors (um)",
                default=0.5,
            )
            self.param(
                "num", self.TypeInt, "Number of matched unit resistors", default=4
            )
            self.param(
                "dummy",
                self.TypeInt,
                "Dummy unit resistors added at each end of the row",
                default=1,
            )
            self.param(
                "rows",
                self.TypeInt,
                "Fold the num unit resistors into this many parallel rows "
                "(boustrophedon order) instead of one long row -- keeps a "
                "long resistor string's bounding box roughly square. Must "
                "be >= 1; default 1 reproduces the original single-row "
                "layout.",
                default=1,
            )
            self.param(
                "series",
                self.TypeBoolean,
                "Join the num unit resistors end to end (R<i>_B to "
                "R<i + 1>_A) with short local-metal jumpers so the array is "
                "one logical series resistor; default False draws "
                "independent units (issue #2997)",
                default=False,
            )
            self.param(
                "runs",
                self.TypeInt,
                "The default of 1 draws straight units, including on gf180mcu. "
                "On sky130 only, an even count of 2 or more draws one serpentine "
                "poly body with that many parallel runs joined by poly bridges. "
                "Both contacted heads are on the same side. length_um is then "
                "the total body length and the cell extracts as one device "
                "(issue #8605)",
                default=1,
            )
            self.param(
                "flavor",
                self.TypeString,
                "Poly-resistor flavour selecting the recognised device class "
                "by which implant/precision-resistor masks cover each body: "
                "'generic' (default, the base sheet-rho flavour -- "
                "res_generic_po on sky130, ppolyf_u on gf180mcu, rsil on "
                "sg13g2/sg13cmos5l; also spelled 'rsil' on both), or, on "
                "sky130, 'high' (res_high_po) / 'xhigh' "
                "(res_xhigh_po), or, on gf180mcu, '1k' / '2k' / '3k' "
                "(ppolyf_u_1k/_2k/_3k, selected at extraction time via "
                "'klt extract --deck-option poly_res='), or, on sg13g2, "
                "'rppd' (260 ohm/sq) / 'rhigh' (1360 ohm/sq) for the "
                "higher-sheet-rho flavours (issues #463/#1451/#1550)",
                default=_DEFAULT_RES_FLAVOR,
            )
            self.param(
                "metal_level",
                self.TypeInt,
                "Draw a metal-layer resistor body instead of poly: 0 "
                "(default) draws the original poly-body resistor selected "
                "by 'flavor'; 1..5 on sky130 draws that level's "
                "res_generic_mN device (met1..met5, its own resistor-ID "
                "marker, and an end via/landing-pad stack down to the metal "
                "level below) instead, ignoring 'flavor' entirely (issue "
                "#1639)",
                default=0,
            )
            self.param(
                "snap",
                self.TypeBoolean,
                "Poly-body only: round length_um to the nearest multiple of "
                "the PDK manufacturing grid before drawing (default True; "
                "the requested/realised lengths and the resistance delta are "
                "reported in drc_hints.length_snap). False draws length_um "
                "verbatim and only warns (issue #4666)",
                default=True,
            )
            self.param(
                "short_length",
                self.TypeString,
                "Poly-body only: what to do when the (snapped) length_um is "
                "below the deck's SAB/implant minimum mask width -- 'refuse' "
                "(default, error naming the floor) or 'lengthen' (raise to "
                "the smallest on-grid length >= the floor and report the "
                "delta). Ignored when snap is False (issue #4666)",
                default="refuse",
            )
            self.param(
                "poly_layer",
                self.TypeLayer,
                "Resistor body drawing layer",
                default=kdb.LayerInfo(0, 0),
                hidden=True,
            )
            declare_cut_and_metal_params(self, kdb)
            self.param(
                "res_mark_layer",
                self.TypeLayer,
                "Resistor-ID (device-mark) drawing layer covering each unit's "
                "body segment (only used when res_mark_present)",
                default=kdb.LayerInfo(0, 0),
                hidden=True,
            )
            self.param(
                "res_mark_present",
                self.TypeBoolean,
                "Whether res_mark_layer is a real, DRC-checked layer for the "
                "resolved PDK",
                default=False,
                hidden=True,
            )
            declare_res_flavor_params(self, kdb, _MAX_RES_FLAVOR_LAYERS)
            self.param(
                "dummy_layer",
                self.TypeLayer,
                "PDK dummy-device marker drawing layer, covering each dummy "
                "unit resistor's recognised body segment (only used when "
                "dummy_present)",
                default=kdb.LayerInfo(0, 0),
                hidden=True,
            )
            declare_dummy_marker_params(self)
            # Zero metal floors select _res_unit_layout's generic poly-body geometry.
            self.param(
                "metal_res_via_min_w_um",
                self.TypeDouble,
                "Minimum drawn side (um) for metal_level's end via on the "
                "resolved PDK family -- 0.0 leaves the generic "
                "CONTACT_SIZE_UM cut unchanged",
                default=0.0,
                hidden=True,
            )
            self.param(
                "metal_res_via_enclosure_min_um",
                self.TypeDouble,
                "Minimum enclosure (um) of metal_level's end via by the body "
                "and landing-pad layers on the resolved PDK family -- 0.0 "
                "leaves the generic ENCLOSURE_MARGIN_UM unchanged",
                default=0.0,
                hidden=True,
            )
            self.param(
                "metal_res_via_space_min_um",
                self.TypeDouble,
                "Minimum spacing (um) between metal_level's end vias on "
                "adjacent unit resistors on the resolved PDK family -- 0.0 "
                "draws exactly the requested spacing_um",
                default=0.0,
                hidden=True,
            )
            self.param(
                "metal_res_landing_min_um",
                self.TypeDouble,
                "Minimum drawn side (um), in both dimensions, of metal_level's "
                "end landing pad on the resolved PDK variant (issue #8363: "
                "the native top-metal MT.1/MT.4 floor on gf180mcu's Metal5) "
                "-- 0.0 leaves the generic end head unchanged",
                default=0.0,
                hidden=True,
            )
            self.param(
                "metal_res_landing_grid_um",
                self.TypeDouble,
                "Manufacturing grid (um) the landing pad's edges are drawn on "
                "(issue #8363) -- 0.0 draws them centred on the body, ungridded",
                default=0.0,
                hidden=True,
            )
            # Issue #2449: rectangular precision-poly end contact (sky130
            # high/xhigh licon.1b/c = 0.19um x 2.0um); 0.0 = square cut.
            self.param(
                "end_contact_w_um",
                self.TypeDouble,
                "Rectangular end-contact extent (um) along the current-flow "
                "axis -- 0.0 draws the ordinary square cut",
                default=0.0,
                hidden=True,
            )
            self.param(
                "end_contact_h_um",
                self.TypeDouble,
                "Rectangular end-contact extent (um) across the current-flow "
                "axis -- 0.0 draws the ordinary square cut",
                default=0.0,
                hidden=True,
            )
            # Issue #3000: gf180mcu salicide block (SAB) clearance from the
            # end contacts (SB.4); 0.0 = the generic enclosure margin.
            self.param(
                "res_contact_space_um",
                self.TypeDouble,
                "Minimum space (um) from the body-segment marker / salicide "
                "block to the end contact -- 0.0 keeps the generic margin",
                default=0.0,
                hidden=True,
            )
            # Issue #5704: sky130 high/xhigh end-head extension to the PDK's
            # 2.16um precision-resistor contact-extension rule (licon.1c +
            # li.5); 0.0 = the generic enclosure-derived head.
            self.param(
                "res_head_len_um",
                self.TypeDouble,
                "Minimum end-head length (um) along the current-flow axis -- "
                "0.0 keeps the generic enclosure-derived head",
                default=0.0,
                hidden=True,
            )
            # Issue #8605: the step a serpentine's run/gap lengths are counted
            # in (the poly mfg grid under `snap`); 0.0 = the layout's dbu.
            self.param(
                "res_run_grid_um",
                self.TypeDouble,
                "Step (um) the serpentine run and gap lengths are counted in "
                "-- 0.0 uses the layout database unit",
                default=0.0,
                hidden=True,
            )
            # Issue #8651: the deck's minimum poly spacing, floor of a headless gap.
            self.param(
                "res_poly_min_space_um",
                self.TypeDouble,
                "Minimum poly spacing (um) between two headless serpentine "
                "runs -- 0.0 keeps only the requested spacing_um",
                default=0.0,
                hidden=True,
            )
            self.param(
                "res_poly_heads_only",
                self.TypeBoolean,
                "Draw poly_layer as only the two end heads (the resistive "
                "body is the res_mark_layer segment alone, abutting them) -- "
                "the IHP sg13g2 PCell convention (issue #2679)",
                default=False,
                hidden=True,
            )

            # Append the mask grids to preserve existing positional PCell parameters.
            for i in range(_MAX_RES_FLAVOR_LAYERS):
                self.param(
                    f"res_flavor_{i}_grid_um",
                    self.TypeDouble,
                    "Manufacturing grid (um) for the outward mask enclosure",
                    default=0.0,
                    hidden=True,
                )
            # Appended for the same reason (issue #11397): the npc a poly
            # licon needs on sky130 (licon.15), absent for metal_level.
            declare_npc_params(self, kdb)

        def display_text_impl(self) -> str:
            return (
                f"res_array(l={self.length_um},w={self.width_um},"
                f"n={self.num},rows={self.rows},flavor={self.flavor},"
                f"metal_level={self.metal_level})"
            )

        def produce_impl(self) -> None:
            dbu = self.layout.dbu
            li_poly = self.layout.layer(self.poly_layer)
            li_contact = self.layout.layer(self.contact_layer)
            li_metal = self.layout.layer(self.metal_layer)
            info = _layout_info(self, dbu)
            unit_boxes = info["unit"]["boxes_um"]
            all_cells = info["cells"] + info["dummy_cells"]
            for c in all_cells:
                for role, li in (
                    ("poly", li_poly),
                    ("contact", li_contact),
                    ("metal", li_metal),
                ):
                    _insert_boxes(
                        self.cell, li, dbu, unit_boxes[role], c["x0_um"], c["y0_um"]
                    )

            # Issue #2997: series joints, on the unit end pads' layer (the
            # body layer for a metal_level resistor, whose end pad is the
            # body itself).
            _insert_boxes(
                self.cell,
                li_poly if self.metal_level else li_metal,
                dbu,
                _series_joint_boxes(info, self.series),
                0.0,
                0.0,
            )

            # Draw the PDK resistor-ID marker, plus every requires-mask the
            # requested flavour needs (none on sky130's `res_generic_po`, two
            # on gf180mcu's `ppolyf_u` and sg13g2's `rsil`, three on sg13g2's
            # `rppd`, four on its `rhigh` -- issue #1451) and, on gf180mcu's
            # high-sheet flavours, the contacted-head Pplus (issue #10214) --
            # on every unit, dummies included, since they are structurally
            # real unit resistors too (mirrors `mos_array`'s dummy gates,
            # which are drawn identically to real ones). Where a mask sits --
            # body segment, contacted heads or whole unit, and how far it runs
            # past that box -- is `_res_flavor_mask_boxes_um`'s, from the
            # slot's placement; see :func:`_res_unit_layout` for why the
            # marker box excludes the contacted end pads.
            marker_boxes = unit_boxes["marker"]
            for present, layer_param, placement in [
                (self.res_mark_present, self.res_mark_layer, (0.0, 0.0, 0.0, 0.0, 0.0)),
            ] + [
                (
                    getattr(self, f"res_flavor_{i}_present"),
                    getattr(self, f"res_flavor_{i}_layer"),
                    (
                        getattr(self, f"res_flavor_{i}_head_implant_um"),
                        getattr(self, f"res_flavor_{i}_head_enclosure_um"),
                        getattr(self, f"res_flavor_{i}_side_extension_um"),
                        getattr(self, f"res_flavor_{i}_end_extension_um"),
                        getattr(self, f"res_flavor_{i}_grid_um"),
                    ),
                )
                for i in range(_MAX_RES_FLAVOR_LAYERS)
            ]:
                if not present:
                    continue
                li_mark = self.layout.layer(layer_param)
                for c in all_cells:
                    # Per unit: a mask grid is met where the unit is placed.
                    origin = (c["x0_um"], c["y0_um"])
                    boxes = _res_flavor_mask_boxes_um(
                        info, marker_boxes, origin, *placement
                    )
                    _insert_boxes(self.cell, li_mark, dbu, boxes, *origin)

            # Dummy-device marker (issue #491): drawn only over
            # dummy_cells' recognised body footprint (the same marker_boxes
            # span the resistor-ID marker above uses) -- never over a real
            # cell -- so `klt extract`'s existing dummy-suppression guards
            # (#295/#462) drop these dummy resistor bodies from the
            # extracted netlist instead of reporting them as unmatched
            # devices under `klt lvs`.
            if self.dummy_present and info["dummy_cells"]:
                li_dummy = self.layout.layer(self.dummy_layer)
                for c in info["dummy_cells"]:
                    _insert_boxes(
                        self.cell, li_dummy, dbu, marker_boxes, c["x0_um"], c["y0_um"]
                    )

            # Issue #2585: clamp every cut on a fixed-size cut/via layer down
            # to that size, inside the unchanged generic-budget layout.
            _clamp_cut_boxes(
                self.cell,
                li_contact,
                dbu,
                self.contact_fixed_size_um,
                self.mfg_grid_um,
            )

            # Issue #11397: cap every end contact on the poly body with npc
            # (sky130 licon.15), after the clamp so it is the drawn cut that
            # is enclosed. The precision flavours' whole-unit npc box
            # (issue #3077) already covers theirs; this merges into it.
            _draw_pcell_npc(self, li_contact, li_poly, dbu)

    return {"res_array": _ResArrayPCell}

"""``cap_array`` reference generator PCell for ``klt gen`` (issue #1698).

Split out of ``gen.py`` as one of ten per-family ``_build_<family>_pcell()``
factories relocated into this package -- see ``gen_pcells/__init__.py`` for
the package-level rationale. The PCell class defined here delegates its
actual geometry to :func:`~klayout_tools.gen._cap_array_layout`, which stays
in ``gen.py`` alongside the other per-family layout/geometry helpers (this
submodule only imports it, never the reverse).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

from ._cap_bank import (
    cap_bank_pcell_geometry,
    declare_cap_bank_params,
    produce_cap_bank,
)
from ._common_params import DynamicPCellAttrs


def _top_requires_layers(pcell: Any) -> list:
    """Layer params of every present ``cap_top_requires_<i>`` mask."""
    from klayout_tools.gen import _MAX_CAP_TOP_PLATE_REQUIRES

    return [
        getattr(pcell, f"cap_top_requires_{i}_layer")
        for i in range(_MAX_CAP_TOP_PLATE_REQUIRES)
        if getattr(pcell, f"cap_top_requires_{i}_present")
    ]


def _clamp_top_via(pcell: Any) -> None:
    """Issue #2585: clamp every top-plate cut on a fixed-size cut/via layer
    down to that size (no-op when the family has no such layer)."""
    from klayout_tools.gen import _clamp_cut_boxes

    if pcell.cap_top_via_present and pcell.cap_top_via_fixed_size_um > 0.0:
        _clamp_cut_boxes(
            pcell.cell,
            pcell.layout.layer(pcell.cap_top_via_layer),
            pcell.layout.dbu,
            pcell.cap_top_via_fixed_size_um,
        )


def _produce_parallel(
    pcell: Any, boxes: dict[str, list], top_requires_layers: list
) -> None:
    """``connect='parallel'`` (issue #3022): the shared bottom plate,
    every unit's top plate (+ requires masks), the top-plate via
    grids and the strap/escape metal, all in absolute coordinates.

    Module-level (not a PCell method) so it stays out of
    ``_build_cap_array_pcell``'s cyclomatic-complexity budget."""
    from klayout_tools.gen import _insert_boxes

    dbu = pcell.layout.dbu
    cell = pcell.cell
    _insert_boxes(
        cell,
        pcell.layout.layer(pcell.cap_bottom_plate_layer),
        dbu,
        boxes["bottom_plate"],
        0.0,
        0.0,
    )
    plate_layers = [
        pcell.layout.layer(pcell.cap_top_plate_layer),
        *(pcell.layout.layer(lp) for lp in top_requires_layers),
    ]
    for li in plate_layers:
        _insert_boxes(cell, li, dbu, boxes["top_plate"], 0.0, 0.0)
    if pcell.cap_top_via_present:
        li_via = pcell.layout.layer(pcell.cap_top_via_layer)
        _insert_boxes(cell, li_via, dbu, boxes["top_via"], 0.0, 0.0)
        _clamp_top_via(pcell)
    if pcell.cap_top_via_metal_present:
        _insert_boxes(
            cell,
            pcell.layout.layer(pcell.cap_top_via_metal_layer),
            dbu,
            boxes["top_via_metal"],
            0.0,
            0.0,
        )


def _produce_stack(
    pcell: Any, boxes: dict[str, list], top_requires_layers: list
) -> None:
    """``stack=2`` (issue #3332): the ``connect='parallel'`` bank plus the
    second MiM level (capm2 on the met4 middle plate, via4, met5) and the
    outer-plate strap. Drawn on top of :func:`_produce_parallel`'s layers, so
    the met3/capm/via3/met4 boxes in ``boxes`` replace its own."""
    from klayout_tools.gen import _insert_boxes

    _produce_parallel(pcell, boxes, top_requires_layers)
    dbu = pcell.layout.dbu
    for layer, key in (
        (pcell.cap2_top_plate_layer, "cap2_top_plate"),
        (pcell.cap2_top_via_layer, "cap2_top_via"),
        (pcell.cap2_top_via_metal_layer, "cap2_top_via_metal"),
    ):
        _insert_boxes(pcell.cell, pcell.layout.layer(layer), dbu, boxes[key], 0.0, 0.0)


def _produce_bank(pcell: Any, info: dict[str, Any], top_requires_layers: list) -> bool:
    """Draw the bank for ``stack=2`` / ``connect='parallel'`` -- the
    separate-plate bank (issue #8882) where the variant draws one, else the
    shared-plate bank; ``False`` (nothing drawn) for the independent per-unit
    layout."""
    bank = info.get("bank")
    if bank is not None:
        produce_cap_bank(pcell, bank, top_requires_layers)
        _clamp_top_via(pcell)
    elif pcell.stack == 2:
        _produce_stack(pcell, info["stack"]["boxes_um"], top_requires_layers)
    elif pcell.connect == "parallel":
        _produce_parallel(pcell, info["parallel"]["boxes_um"], top_requires_layers)
    else:
        return False
    return True


def _declare_cap2_params(pcell: Any) -> None:
    """Declare the hidden second-level (``stack=2``) layer/geometry params
    (issue #3332) -- module-level to keep ``_build_cap_array_pcell`` inside
    the complexity budget."""
    import klayout.db as kdb

    for name, desc in (
        ("cap2_top_plate_layer", "Second-level MiM top-plate layer"),
        ("cap2_top_via_layer", "Second-level top-plate via layer"),
        ("cap2_top_via_metal_layer", "Second-level landing-metal layer"),
    ):
        pcell.param(
            name, pcell.TypeLayer, desc, default=kdb.LayerInfo(0, 0), hidden=True
        )
    pcell.param(
        "cap2_present",
        pcell.TypeBoolean,
        "Whether the resolved PDK family has a verified second level",
        default=False,
        hidden=True,
    )
    for name, desc in (
        ("cap2_via_side_um", "Second-level via side (um)"),
        ("cap2_metal_min_w_um", "Second-level landing-metal min width (um)"),
        (
            "cap2_metal_via_enclosure_um",
            "Second-level landing-metal enclosure of its via (um)",
        ),
    ):
        pcell.param(name, pcell.TypeDouble, desc, default=0.0, hidden=True)


def _stack_geometry(pcell: Any) -> dict[str, float] | None:
    """The second level's geometry floors when ``stack=2``, else ``None``."""
    if pcell.stack != 2:
        return None
    return {
        "cap2_via_side_um": pcell.cap2_via_side_um,
        "cap2_metal_min_w_um": pcell.cap2_metal_min_w_um,
        "cap2_metal_via_enclosure_um": pcell.cap2_metal_via_enclosure_um,
    }


def _build_cap_array_pcell() -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build the ``cap_array`` reference generator's PCell -- a capacitor array.

    Defined inside a function (not at module scope) so importing
    ``klayout_tools.gen`` doesn't pay ``klayout.db``'s load cost until a
    caller actually runs a generator -- the same lazy-import discipline
    ``layers.py``/``render.py`` use for the same reason. See
    :func:`_build_pcell_classes`, the thin composer that merges every
    per-family factory's single-entry dict together.
    """
    import klayout.db as kdb

    from klayout_tools.gen import (
        _MAX_CAP_TOP_PLATE_REQUIRES,
        _cap_array_layout,
        _insert_boxes,
    )

    class _CapArrayPCell(DynamicPCellAttrs, kdb.PCellDeclarationHelper):
        """Unit MiM capacitor array: a row of ``num`` matched unit cells
        (see :func:`_cap_unit_layout`), each a top-plate-metal-over-
        bottom-plate-metal MiM stack with a top-plate via + local-metal
        landing pad -- the capacitor sibling of ``res_array`` (issue
        #1117)."""

        cap_bottom_plate_layer: kdb.LayerInfo
        cap_bottom_plate_margin_min_um: float
        cap_min_spacing_um: float
        cap_top_plate_layer: kdb.LayerInfo
        cap_top_via_layer: kdb.LayerInfo
        cap_top_via_metal_layer: kdb.LayerInfo
        cap_top_via_metal_min_w_um: float
        cap_top_via_metal_present: bool
        cap_top_contact_array: list
        cap_top_escape_clearance_min_um: float
        cap_top_via_min_w_um: float
        cap_top_via_present: bool
        num: int
        plate_h_um: float
        plate_w_um: float
        sites: list
        spacing_um: float

        def __init__(self) -> None:
            super().__init__()
            self.param(
                "plate_w_um",
                self.TypeDouble,
                "Unit top-plate width (um)",
                default=5.0,
            )
            self.param(
                "plate_h_um",
                self.TypeDouble,
                "Unit top-plate height (um)",
                default=5.0,
            )
            self.param(
                "spacing_um",
                self.TypeDouble,
                "Spacing between unit capacitors (um)",
                default=0.5,
            )
            self.param(
                "num", self.TypeInt, "Number of matched unit capacitors", default=4
            )
            p: Any = self
            self.param(
                "connect",
                p.TypeString,
                "'independent' draws num separate capacitors; 'parallel' "
                "connects the units into one two-terminal capacitor of num x C_unit",
                default="independent",
            )
            self.param(
                "top_via_pitch_um",
                p.TypeDouble,
                "connect='parallel' only: pitch (um) of the top-plate via "
                "grid over each unit (0 uses the PDK default)",
                default=0.0,
            )
            self.param(
                "stack",
                p.TypeInt,
                "1 draws one MiM level; 2 (sky130, needs connect='parallel') "
                "stacks the met4/capm2 level over the met3/capm one with the "
                "outer plates strapped (ports C_OUTER/C_MID)",
                default=1,
            )
            self.param(
                "sites",
                self.TypeList,
                "connect='parallel' on gf180mcuD only: [column, row] grid "
                "positions of the units, one unit per site at the pitch unit + "
                "spacing on each axis; [] places num units in a row",
                default=[],
            )
            _declare_cap2_params(self)
            declare_cap_bank_params(self)
            self.param(
                "cap_top_plate_layer",
                self.TypeLayer,
                "MiM top-plate drawing layer",
                default=kdb.LayerInfo(0, 0),
                hidden=True,
            )
            self.param(
                "cap_bottom_plate_layer",
                self.TypeLayer,
                "MiM bottom-plate drawing layer",
                default=kdb.LayerInfo(0, 0),
                hidden=True,
            )
            self.param(
                "cap_top_via_layer",
                self.TypeLayer,
                "Top-plate via drawing layer (only used when cap_top_via_present)",
                default=kdb.LayerInfo(0, 0),
                hidden=True,
            )
            self.param(
                "cap_top_via_present",
                self.TypeBoolean,
                "Whether cap_top_via_layer is a real, DRC-checked layer for "
                "the resolved PDK",
                default=False,
                hidden=True,
            )
            self.param(
                "cap_top_via_metal_layer",
                self.TypeLayer,
                "Top-plate via landing-metal drawing layer (only used when "
                "cap_top_via_metal_present)",
                default=kdb.LayerInfo(0, 0),
                hidden=True,
            )
            self.param(
                "cap_top_via_metal_present",
                self.TypeBoolean,
                "Whether cap_top_via_metal_layer is a real, DRC-checked "
                "layer for the resolved PDK",
                default=False,
                hidden=True,
            )
            self.param(
                "cap_top_via_metal_min_w_um",
                self.TypeDouble,
                "Minimum drawn width (um) for the top-plate via landing pad "
                "on the resolved PDK family (issue #1455) -- 0.0 for a "
                "family with no override, leaving the generic landing-pad "
                "size unchanged",
                default=0.0,
                hidden=True,
            )
            self.param(
                "cap_top_via_min_w_um",
                self.TypeDouble,
                "Minimum drawn side (um) for the top-plate via itself on the "
                "resolved PDK family (issue #1555) -- 0.0 leaves the generic "
                "CONTACT_SIZE_UM cut unchanged",
                default=0.0,
                hidden=True,
            )
            self.param(
                "cap_bottom_plate_margin_min_um",
                self.TypeDouble,
                "Minimum distance (um) the bottom plate extends past the top "
                "plate on the resolved PDK family (issue #1555) -- 0.0 "
                "leaves the generic CAP_BOTTOM_PLATE_MARGIN_UM unchanged",
                default=0.0,
                hidden=True,
            )
            self.param(
                "cap_min_spacing_um",
                self.TypeDouble,
                "Minimum spacing (um) between adjacent unit capacitors on "
                "the resolved PDK family (issue #1555) -- 0.0 draws exactly "
                "the requested spacing_um",
                default=0.0,
                hidden=True,
            )
            self.param(
                "cap_top_contact_array",
                self.TypeList,
                "CapTopContactArray values, or [] for one top-plate cut",
                default=[],
                hidden=True,
            )
            self.param(
                "cap_top_escape_clearance_min_um",
                self.TypeDouble,
                "Minimum distance (um) from the bottom plate's top edge to "
                "the top-plate escape pad on the resolved PDK family (issue "
                "#8914) -- 0.0 leaves the generic CAP_TOP_ESCAPE_CLEARANCE_UM "
                "unchanged",
                default=0.0,
                hidden=True,
            )
            # One static slot per mask the *widest* family in
            # `_PDK_CAP_TOP_PLATE_REQUIRES` needs (issue #1555), mirroring
            # `_ResArrayPCell`'s own `res_flavor_<i>_*` slots: a KLayout
            # PCell's parameter list is fixed at declaration time, so the
            # count comes from `_MAX_CAP_TOP_PLATE_REQUIRES` rather than the
            # resolved family, and a family needing fewer (or no) masks
            # simply leaves its tail slots absent.
            for i in range(_MAX_CAP_TOP_PLATE_REQUIRES):
                self.param(
                    f"cap_top_requires_{i}_layer",
                    self.TypeLayer,
                    f"Top-plate requires-mask #{i} (e.g. gf180mcu's CAP_MK "
                    "or MIM_L_MK) drawn over the top plate for device "
                    f"recognition (only used when cap_top_requires_{i}_present)",
                    default=kdb.LayerInfo(0, 0),
                    hidden=True,
                )
                self.param(
                    f"cap_top_requires_{i}_present",
                    self.TypeBoolean,
                    f"Whether cap_top_requires_{i}_layer is a real layer the "
                    "resolved PDK family's own MiM device class requires over "
                    "the top plate",
                    default=False,
                    hidden=True,
                )
            # Fixed drawn side of every cut on cap_top_via_layer (issue #2585) --
            # harness-computed by `cut_fixed_size_um` from the resolved PDK
            # family and layer. `0.0` (no upper size bound) leaves the cuts
            # exactly as laid out; see `gen._clamp_cut_boxes`.
            self.param(
                "cap_top_via_fixed_size_um",
                self.TypeDouble,
                "Fixed drawn side (um) every cut on cap_top_via_layer is clamped "
                "down to on the resolved PDK family -- 0.0 leaves the "
                "generator's own cut size unchanged",
                default=0.0,
                hidden=True,
            )

        def display_text_impl(self) -> str:
            return f"cap_array(w={self.plate_w_um},h={self.plate_h_um},n={self.num})"

        def produce_impl(self) -> None:
            p: Any = self  # new params aren't in the PCell stubs
            dbu = self.layout.dbu
            li_top = self.layout.layer(self.cap_top_plate_layer)
            li_bottom = self.layout.layer(self.cap_bottom_plate_layer)
            info = _cap_array_layout(
                self.plate_w_um,
                self.plate_h_um,
                self.spacing_um,
                self.num,
                self.cap_top_via_metal_min_w_um,
                self.cap_top_via_min_w_um,
                self.cap_bottom_plate_margin_min_um,
                self.cap_min_spacing_um,
                p.connect,
                p.top_via_pitch_um,
                p.stack,
                _stack_geometry(p),
                self.cap_top_escape_clearance_min_um,
                p.sites,
                cap_bank_pcell_geometry(p),
                self.cap_top_contact_array,
            )
            unit_boxes = info["unit"]["boxes_um"]
            # Every extra mask this family's own MiM device class requires
            # over the top plate (issue #1555) -- drawn exactly coincident
            # with the top plate, since `extract.py` intersects them with it
            # (`capacitor_plate_regions`) and any shortfall would narrow the
            # recognised plate. Empty on sky130/sg13g2, whose curated decks
            # set no `top_plate_requires`; `CAP_MK`/`MIM_L_MK` on gf180mcu.
            top_requires_layers = _top_requires_layers(self)
            if _produce_bank(self, info, top_requires_layers):
                return
            for c in info["cells"]:
                _insert_boxes(
                    self.cell,
                    li_bottom,
                    dbu,
                    unit_boxes["bottom_plate"],
                    c["x0_um"],
                    c["y0_um"],
                )
                _insert_boxes(
                    self.cell,
                    li_top,
                    dbu,
                    unit_boxes["top_plate"],
                    c["x0_um"],
                    c["y0_um"],
                )
                for layer_param in top_requires_layers:
                    _insert_boxes(
                        self.cell,
                        self.layout.layer(layer_param),
                        dbu,
                        unit_boxes["top_plate"],
                        c["x0_um"],
                        c["y0_um"],
                    )
                if self.cap_top_via_present:
                    li_via = self.layout.layer(self.cap_top_via_layer)
                    _insert_boxes(
                        self.cell,
                        li_via,
                        dbu,
                        unit_boxes["top_via"],
                        c["x0_um"],
                        c["y0_um"],
                    )
                if self.cap_top_via_metal_present:
                    li_via_metal = self.layout.layer(self.cap_top_via_metal_layer)
                    _insert_boxes(
                        self.cell,
                        li_via_metal,
                        dbu,
                        unit_boxes["top_via_metal"],
                        c["x0_um"],
                        c["y0_um"],
                    )

            # Issue #2585: clamp every cut on a fixed-size cut/via layer down
            # to that size, inside the unchanged generic-budget layout.
            _clamp_top_via(self)

    return {"cap_array": _CapArrayPCell}

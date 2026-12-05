"""``diode`` reference generator PCell for ``klt gen`` (issues #4300, #6614).

Geometry comes from :func:`klayout_tools.gen_diode._diode_layout`, shared with
the describe/validate callbacks in ``gen_describe.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb

from ._common_params import DynamicPCellAttrs

#: Layer-role params, in declaration order; each maps to a hidden ``TypeLayer``
#: param named ``<role>_layer`` resolved by ``_diode_layer_params``. A role the
#: PDK family does not draw (sky130 has no ``esd_mark``/Dualgate, gf180mcu no
#: ``hvi``) gets a placeholder layer and is never inserted.
DIODE_LAYER_ROLES = (
    "active",
    "tap",
    "nplus",
    "pplus",
    "well",
    "hvi",
    "diode_mark",
    "esd_mark",
    "contact",
    "metal",
)


def _build_diode_pcell() -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build the ``diode`` generator's PCell -- a sky130/gf180mcu junction diode.

    Defined inside a function so importing ``klayout_tools.gen`` doesn't pay
    ``klayout.db``'s load cost until a generator runs (same discipline as the
    sibling ``_build_<family>_pcell`` factories).
    """
    import klayout.db as kdb

    from klayout_tools.gen import _insert_boxes
    from klayout_tools.gen_diode import _diode_layout

    class _DiodePCell(DynamicPCellAttrs, kdb.PCellDeclarationHelper):
        """Junction diode (issues #4300, #6614): ``kind`` selects
        n+/p-substrate (``n_psub``) or p+/nwell (``p_nwell``);
        ``voltage_class`` picks the PDK flavour -- sky130 ``11v0`` adds the
        ``hvi`` implant, gf180mcu ``06v0`` adds ``Dualgate``. Never draws
        sky130's ``areaid.ed`` (81/19)."""

        kind: str
        length_um: float
        voltage_class: str
        width_um: float

        def __init__(self) -> None:
            super().__init__()
            self.param(
                "kind",
                self.TypeString,
                "Junction: 'n_psub' (n+ in p-substrate, default) or "
                "'p_nwell' (p+ in nwell)",
                default="n_psub",
            )
            self.param(
                "voltage_class",
                self.TypeString,
                "sky130: '05v5' (default) or '11v0' (adds the hvi implant); "
                "gf180mcu: '06v0' (its only flavour, and the default there)",
                default="05v5",
            )
            self.param(
                "width_um",
                self.TypeDouble,
                "Junction diffusion width (um)",
                default=2.0,
            )
            self.param(
                "length_um",
                self.TypeDouble,
                "Junction diffusion length (um)",
                default=2.0,
            )
            for role in DIODE_LAYER_ROLES:
                self.param(
                    f"{role}_layer",
                    self.TypeLayer,
                    f"{role} drawing layer",
                    default=kdb.LayerInfo(0, 0),
                    hidden=True,
                )

        def display_text_impl(self) -> str:
            return f"diode({self.kind},{self.voltage_class})"

        def produce_impl(self) -> None:
            dbu = self.layout.dbu
            info = _diode_layout(
                self.kind,
                self.voltage_class,
                self.width_um,
                self.length_um,
            )
            for role, boxes in info["boxes"].items():
                layer = getattr(self, f"{role}_layer")
                _insert_boxes(self.cell, self.layout.layer(layer), dbu, boxes)

    return {"diode": _DiodePCell}

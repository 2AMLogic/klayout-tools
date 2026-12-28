"""Primitive ``R``-card resistor models: the deck resistor classes a PDK
ships as a bare ``.model`` with no ``.subckt``, and the model name each one
is written under (issue #10380).

A class with no ``_RESISTOR_MODEL_TABLE`` entry in
:mod:`~klayout_tools.pdk_models` stays unbound, and the unbound-card rewrite
(:func:`~klayout_tools.pdk_spice_cards._unbound_resistor_card`) writes the
deck's own class name as the ``R`` card's model token. For sky130's drawn
metal resistors ``res_generic_m1``..``m5`` that token names no model the
PDK's own ngspice library defines: open_pdks
``f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7``'s
``libs.tech/ngspice/sky130_fd_pr__model__r+c.model.spice`` declares only
the prefixed form, ``.model sky130_fd_pr__res_generic_mN r tc1r=...
rsh={rmN} ...`` (one per metal level), and nothing under
``libs.tech/ngspice`` defines ``res_generic_mN``. So every netlist ``klt
extract --pdk`` / ``klt pex --pdk`` wrote for a marked metal resistor made
ngspice stop at load with ``unknown parameter (res_generic_mN)`` on every
``sky130.lib.spice`` corner, and no request-side option could repair a name
baked into the written deck.

:func:`primitive_resistor_bindings` names the real model instead. The card
keeps its primitive ``R`` shape, value and nodes, so the deck loads under
the PDK's own corner sections. Its ``L=``/``W=`` follow the family's
geometry style (issue #10429): that library sets ``.option scale=1.0u``
(``all.spice``, included by every MOS corner file), so a unit-suffixed
``L=6U`` reached the model as 6 pm -- measured on ngspice 47 as ``@r[l] =
6e-12`` -- where the same family's poly ``X`` calls already wrote ``l=6``.
The card now writes bare micrometres too. The explicit value still sets the
resistance (the model contributes its temperature coefficients only), so
this changes no simulated figure; it makes the geometry mean one thing to
both cards. It is deliberately **not** a ``_RESISTOR_MODEL_TABLE``
entry: that table drives the ``X`` subcircuit call, and a ``.model`` is not
a subcircuit (the #1621 carve-out stands, and ``klt lvs``'s ingestion map
:func:`~klayout_tools.pdk_models.build_device_binding_map` is unchanged).
Held outside ``pdk_models`` so that module stays inside its per-file size
ceiling, the same reason :mod:`~klayout_tools.pdk_model_aliases` gives;
unlike that module's read-side tables this one is read by the writer.
:func:`~klayout_tools.netlist_plain_r_cards.deck_resistor_model_classes`
turns it back into the class name on read.
"""

from __future__ import annotations

from .pdk_families import pdk_variant_family
from .pdk_models import (
    GEOMETRY_STYLE_BARE_UM,
    DeviceBinding,
    geometry_style_for_family,
)

#: The ``DeviceBinding.kind`` of a primitive-``R``-card binding: ``subckt``
#: is the ``.model`` name, and the writer keeps the unbound ``R`` card under
#: it instead of emitting an ``X`` call (``pdk_spice_writer``'s delegate).
RESISTOR_MODEL_BINDING = "resistor_model"

#: (deck_name, pdk_variant_family) -> {deck ResistorDevice.name -> ``.model``
#: name}. Each entry was read off the real fetched install the module
#: docstring cites: the five ``.model sky130_fd_pr__res_generic_mN r`` cards
#: of ``sky130_fd_pr__model__r+c.model.spice``, which every
#: ``sky130.lib.spice`` corner section includes through its
#: ``r+c/res_<corner>__cap_<corner>.spice`` block. sg13g2's
#: ``res_metal1``/``res_metal2`` stay out: its install defines no model for
#: either, and the bare class token is already the documented
#: consumer-supplied-``.model`` reference.
_PRIMITIVE_RESISTOR_MODEL_TABLE: dict[tuple[str, str], dict[str, str]] = {
    ("sky130", "sky130"): {
        f"res_generic_m{level}": f"sky130_fd_pr__res_generic_m{level}"
        for level in range(1, 6)
    },
}


def primitive_resistor_models(deck_name: str, pdk_variant: str) -> dict[str, str]:
    """``{deck class -> ``.model`` name}`` for ``deck_name`` written against
    ``pdk_variant``'s family. ``{}`` for a pair with no curated entry, so
    every other deck writes the class name as its model token exactly as
    before."""
    family = pdk_variant_family(pdk_variant)
    return dict(_PRIMITIVE_RESISTOR_MODEL_TABLE.get((deck_name, family), {}))


def primitive_resistor_bindings(
    deck_name: str, pdk_variant: str
) -> dict[str, DeviceBinding]:
    """``{deck class -> DeviceBinding}`` to merge into ``klt extract --pdk``'s
    binding map (alongside :func:`~klayout_tools.pdk_models
    .resolve_device_bindings`'s) for the classes
    :func:`primitive_resistor_models` names. Each binding's :attr:`kind` is
    :data:`RESISTOR_MODEL_BINDING` and its ``subckt`` the ``.model`` name;
    the terminals are the class's own two, which the ``R`` card keeps in the
    deck's extraction order, and ``geometry_style`` is the family's (issue
    #10429), the one its ``X`` calls are written in. ``{}`` without a curated
    entry."""
    style = geometry_style_for_family(pdk_variant_family(pdk_variant))
    return {
        device_class: DeviceBinding(
            RESISTOR_MODEL_BINDING, model, ("A", "B"), geometry_style=style
        )
        for device_class, model in primitive_resistor_models(
            deck_name, pdk_variant
        ).items()
    }


def bare_um_primitive_resistor_models() -> frozenset[str]:
    """The UPPER-CASED ``.model`` names of every family whose geometry style
    is bare micrometres -- the read-side mirror of the ``geometry_style``
    :func:`primitive_resistor_bindings` stamps (issue #10429), so ``klt lvs``
    reads a bare ``L=``/``W=`` under exactly the models the writer writes one
    for. Upper-cased as ``kdb.NetlistSpiceReader`` hands a model token over."""
    return frozenset(
        model.upper()
        for (_deck, family), models in _PRIMITIVE_RESISTOR_MODEL_TABLE.items()
        if geometry_style_for_family(family) == GEOMETRY_STYLE_BARE_UM
        for model in models.values()
    )


def deck_primitive_resistor_models(deck_name: str | None) -> dict[str, str]:
    """``{deck class -> ``.model`` name}`` across every family ``deck_name``
    has a curated entry for -- the read-side view, where a ``klt lvs``
    request names a ``deck`` but not the PDK its layout netlist was written
    against. ``{}`` without a deck."""
    if deck_name is None:
        return {}
    merged: dict[str, str] = {}
    for (deck, _family), models in _PRIMITIVE_RESISTOR_MODEL_TABLE.items():
        if deck == deck_name:
            merged.update(models)
    return merged

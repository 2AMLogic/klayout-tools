"""The ``kdb.NetlistSpiceWriterDelegate`` behind ``klt extract --pdk``'s model
bindings, and the bound ``X``-card path it dispatches to.

Split out of :mod:`klayout_tools.pdk_models` (issue #8231), which now holds
only the curated binding tables and the geometry helpers -- the boundary its
own docstring states ("the table stays a single small module so a future
``klt pdk device`` resolver can replace it without touching the delegate
plumbing"). This module is that plumbing. The rewrites of *unbound* devices'
default cards (issues #1558, #1927/#1157 and #2355) live in the sibling
:mod:`klayout_tools.pdk_spice_cards`; :func:`_write_unbound_device` there is
the one entry point this module calls.

Import direction: this module imports the tables from ``pdk_models`` at module
level, and ``pdk_models`` imports this one *inside* its thin public wrapper,
so the pair is acyclic -- the idiom :mod:`klayout_tools.pdk_diode_models`
uses. ``klayout.db`` is imported only inside :func:`create_model_binding_delegate`,
so importing neither module ever loads KLayout's database extension.

User-facing behaviour (per-family binding table, card shapes, geometry
styles, scope limits) is documented in ``docs/cli/extract.md`` -> "SPICE model
binding"; LVS-side ingestion is in ``docs/cli/lvs.md`` -> "Per-deck coverage".
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from .pdk_models import (
    _PARAM_PRECISION_UM,
    GEOMETRY_STYLE_BARE_UM,
    MOS_FLAVOUR_PROPERTY,
    DeviceBinding,
    _select_bipolar_variant,
    equivalent_rectangle_um,
    format_um,
    format_um2,
)
from .pdk_resistor_models import RESISTOR_MODEL_BINDING
from .pdk_spice_cards import (
    _device_param,
    _name_and_pins,
    _write_resistor_card_with_geometry,
    _write_unbound_device,
)

if TYPE_CHECKING:
    import klayout.db as kdb


def _bound_name_and_pins(
    delegate: kdb.NetlistSpiceWriterDelegate,
    device: kdb.Device,
    binding: DeviceBinding,
) -> tuple[str, str]:
    """``(name, pins)`` for a *bound* device: its nets joined in the fixed,
    hand-curated order of ``binding.terminals``, not the class's own
    extraction order (see ``docs/cli/extract.md`` -> "Device-card node order
    matches the bound subcircuit's own declared order"). No dangling-terminal
    guard, unlike ``pdk_spice_cards._connected_name_and_pins``."""
    terminal_ids = {
        terminal.name: terminal.id()
        for terminal in device.device_class().terminal_definitions()
    }
    nets = [device.net_for_terminal(terminal_ids[name]) for name in binding.terminals]
    return _name_and_pins(delegate, device, nets)


def _card_geometry_um(device: kdb.Device, kind: str) -> tuple[float, float]:
    """The ``(length, width)`` a bound ``X`` card states, in micrometres.

    A capacitor or diode states a rectangle at the call site while the
    extractor measures area+perimeter: a MiM plate (``DeviceClassCapacitor``'s
    secondary ``A``/``P``) and a junction diode (``DeviceClassDiode``'s only
    two parameters, identically named). Same recovery, same square fallback
    for a shape no real rectangle matches (issue #5491 reuses #339's path).
    Every other kind reads ``L``/``W`` straight off the device.
    """
    if kind not in ("capacitor", "diode"):
        return _device_param(device, "L") or 0.0, _device_param(device, "W") or 0.0
    area = _device_param(device, "A") or 0.0
    dims = equivalent_rectangle_um(area, _device_param(device, "P") or 0.0)
    if dims is not None:
        return dims
    side = math.sqrt(area) if area > 0.0 else 0.0
    return side, side


def _mos_junction_params(device: kdb.Device, binding: DeviceBinding, style: str) -> str:
    """The leading-space `` AS= AD= PS= PD=`` suffix of a bound MOS ``X``
    card, or ``""`` for every other kind.

    Source/drain junction area+perimeter (issue #695): the extractor measures
    these on every MOS device (see ``DeviceClassMOS4Transistor``'s ``AS``/
    ``AD``/``PS``/``PD``) and both curated PDKs' target subcircuits declare
    matching call-site parameters (verified against a real fetched install --
    see ``pdk_models``' module docstring, "Card shape"), so nothing is dropped
    here the way ``DeviceBinding.dropped_params`` documents for bipolar.
    ``AS``/``AD`` are areas and ``PS``/``PD`` lengths, each written in the
    binding's own ``geometry_style`` exactly as ``L``/``W`` are (issue #1396).
    """
    if binding.kind != "mos":
        return ""
    as_um2 = _device_param(device, "AS") or 0.0
    ad_um2 = _device_param(device, "AD") or 0.0
    ps_um = _device_param(device, "PS") or 0.0
    pd_um = _device_param(device, "PD") or 0.0
    return (
        f" AS={format_um2(as_um2, style)}"
        f" AD={format_um2(ad_um2, style)}"
        f" PS={format_um(ps_um, style)}"
        f" PD={format_um(pd_um, style)}"
    )


def _apply_narrow_fallback(
    binding: DeviceBinding,
    subckt: str,
    name: str,
    length_um: float,
    width_um: float,
    notes: list[str],
) -> str:
    """Return the subckt a MOS device is written against (issue #4575).

    ``subckt`` unchanged unless ``binding`` carries a ``narrow_fallback`` and
    ``subckt`` is the binding's default (no flavour override) and ``width_um``
    is below the fallback threshold; then the fallback subckt, with one
    human-readable line appended to ``notes``.
    """
    if (
        binding.kind != "mos"
        or binding.narrow_fallback is None
        or subckt != binding.subckt
    ):
        return subckt
    min_width_um, fallback_subckt = binding.narrow_fallback
    if round(width_um, _PARAM_PRECISION_UM) >= min_width_um:
        return subckt
    w_txt = format_um(width_um, GEOMETRY_STYLE_BARE_UM)
    l_txt = format_um(length_um, GEOMETRY_STYLE_BARE_UM)
    notes.append(
        f"device {name} (W={w_txt} um, L={l_txt} um) is "
        f"narrower than {subckt}'s smallest width bin "
        f"({min_width_um:g} um); bound to {fallback_subckt}"
    )
    return fallback_subckt


def _write_bound_device(
    delegate: kdb.NetlistSpiceWriterDelegate,
    device: kdb.Device,
    binding: DeviceBinding,
    notes: list[str],
) -> None:
    """Write a device whose class has a curated :class:`DeviceBinding` as its
    ``X`` subcircuit call: ``X<name> <pins> <subckt> <L>= <W>=[ AS= AD= PS=
    PD=]``, in the binding's own parameter spellings and geometry style.
    ``notes`` is the delegate's ``substitution_notes`` list, appended to by
    :func:`_apply_narrow_fallback`.

    The target PDK family's geometry-literal convention (issue #1396) is
    ``binding.geometry_style``: bare micrometres for a deck that sets its own
    ``.option scale`` (sky130), explicit unit suffixes otherwise (gf180mcu,
    and any family with no curated entry).
    """
    style = binding.geometry_style
    name, pins = _bound_name_and_pins(delegate, device, binding)

    # Per-flavour MOS subcircuit override (issue #1111): a device
    # `extract.py` tagged with `MOS_FLAVOUR_PROPERTY` (recognised inside one
    # of the deck's `mos_flavours` markers, e.g. gf180mcu's `Dualgate`)
    # rebinds to that flavour's own real subcircuit instead of the class's
    # default one -- see `DeviceBinding.flavour_subckts`'s own docstring. No-op
    # (falls through to `binding.subckt` below) for an unflavoured device, or
    # a class with no declared flavours at all.
    subckt = binding.subckt
    if binding.kind == "mos" and binding.flavour_subckts:
        flavour_value = device.property(MOS_FLAVOUR_PROPERTY)
        if flavour_value is not None:
            subckt = binding.flavour_subckts.get(str(flavour_value), subckt)

    # sky130 bipolar is a geometry-named family: the variant whose nominal
    # emitter area is nearest the measured `AE`; no geometry parameters.
    if binding.kind == "bipolar":
        subckt = _select_bipolar_variant(
            _device_param(device, "AE") or 0.0, binding.variants
        )
        delegate.emit_line(f"X{name} {pins} {subckt}")
        return

    if binding.states_area_perim:
        # sky130's diode wrappers take the junction's own area and perimeter
        # (issue #9882): state what the extractor measured, in the family's
        # geometry style, rather than an equivalent rectangle's sides.
        area_um2 = _device_param(device, "A") or 0.0
        perim_um = _device_param(device, "P") or 0.0
        delegate.emit_line(
            f"X{name} {pins} {subckt} "
            f"{binding.length_param}={format_um2(area_um2, style)} "
            f"{binding.width_param}={format_um(perim_um, style)}"
        )
        return

    length_um, width_um = _card_geometry_um(device, binding.kind)
    subckt = _apply_narrow_fallback(binding, subckt, name, length_um, width_um, notes)
    delegate.emit_line(
        f"X{name} {pins} {subckt} "
        f"{binding.length_param}={format_um(length_um, style)} "
        f"{binding.width_param}={format_um(width_um, style)}"
        f"{_mos_junction_params(device, binding, style)}"
    )


def create_model_binding_delegate(
    bindings: Mapping[str, DeviceBinding],
    global_nets: Sequence[str] = (),
) -> kdb.NetlistSpiceWriterDelegate:
    """Build a ``kdb.NetlistSpiceWriterDelegate`` that writes any device whose
    class name is a key of ``bindings`` as an ``X`` subcircuit call per its
    :class:`~klayout_tools.pdk_models.DeviceBinding`
    (:func:`_write_bound_device`), and defers every other device (an unbound
    recognised class, e.g. gf180mcu's ``bjt``, or a future deck's new class)
    to KLayout's default primitive-card behavior. ``bindings`` is only read
    (``.get``), so any :class:`~collections.abc.Mapping` is accepted.

    Three *unbound* classes are exceptions to "defers every other device",
    each rewritten by the helper whose docstring owns its rationale (see
    :mod:`klayout_tools.pdk_spice_cards`): an unbound **capacitor** gets the
    bare, value-only ``C`` card (issue #1558); an unbound, *named* **resistor**
    keeps KLayout's default ``R`` card shape but regains the ``L=``/``W=``
    geometry suffix KLayout's own writer drops (issue #1927), a three-terminal
    (bulk-bearing) class becoming an ``X`` subcircuit call instead (issue
    #1157); an unbound **MoM-capacitor** class (``cap_cmomi``/``cap_cmomf``)
    gets a ``PARAMS:``-free, unit-suffixed ``X`` card (issue #2355).

    One *bound* kind is the mirror image (issue #10380): a binding whose
    ``kind`` is :data:`~klayout_tools.pdk_resistor_models
    .RESISTOR_MODEL_BINDING` names a ``.model`` the PDK ships with no
    ``.subckt`` (sky130's ``sky130_fd_pr__res_generic_mN``), so the device
    keeps the unbound ``R`` card shape and writes that model as its token,
    with ``L=``/``W=`` in the binding's geometry style (issue #10429) -- see
    :func:`~klayout_tools.pdk_resistor_models.primitive_resistor_bindings`.

    ``global_nets`` (issue #1503) is an independent, additive concern: when
    non-empty, the delegate's ``write_header`` override emits one
    ``.GLOBAL <net> <net> ...`` card, once, before the first ``.SUBCKT`` --
    the same top-of-file position KLayout's ``NetlistSpiceWriter`` calls
    ``write_header`` from (before it iterates device classes or circuits at
    all -- confirmed against ``dbNetlistSpiceWriter.cc``'s ``do_write``).
    ``extract.py``'s ``_tie_substrate_nets_to_ground`` (issue #1263) uses this
    to make its synthesized substrate identities (``vsubs`` and any
    ``_iso<n>`` variant) SPICE-global, so the one DC-tie shunt written inside
    the ``.SUBCKT`` body reaches every ``X``-instantiation and the
    instantiating testbench's own same-named node alike, rather than being
    trapped as a per-instance-local node -- see that function's docstring for
    the full rationale. Empty (the default) reproduces the pre-#1503
    behavior exactly: no header line, identical output for a caller that
    passes no PDK model bindings and no global nets.

    ``import klayout.db`` is deferred to call time (mirrors every other
    KLayout import in ``extract.py``) so importing this module -- and
    ``pdk_models``, whose public wrapper calls it -- never pays the cost of
    loading the KLayout database module.
    """
    import klayout.db as kdb

    class _ModelBindingSpiceWriterDelegate(kdb.NetlistSpiceWriterDelegate):
        def __init__(
            self, mapping: Mapping[str, DeviceBinding], global_net_names: Sequence[str]
        ) -> None:
            super().__init__()
            self._bindings = mapping
            self._global_nets = list(global_net_names)
            # One human-readable line per device bound to a narrow-width
            # fallback subcircuit (issue #4575); `extract.py` surfaces them in
            # `warnings[]`.
            self.substitution_notes: list[str] = []

        def write_header(self) -> None:
            if self._global_nets:
                self.emit_line(".GLOBAL " + " ".join(self._global_nets))

        def write_device(self, device: kdb.Device) -> None:
            binding = self._bindings.get(device.device_class().name)
            if binding is None:
                # Every unbound class the three rewrites do not own still
                # defers to KLayout's default primitive-card writer.
                if not _write_unbound_device(self, device):
                    super().write_device(device)
                return
            if binding.kind == RESISTOR_MODEL_BINDING:
                # Issue #10380: a `.model` with no `.subckt` keeps the unbound
                # `R` card, written under the model's name and (issue #10429)
                # in the geometry style of the library that defines it.
                if not _write_resistor_card_with_geometry(
                    self, device, binding.subckt, binding.geometry_style
                ):
                    super().write_device(device)
                return
            _write_bound_device(self, device, binding, self.substitution_notes)

    return _ModelBindingSpiceWriterDelegate(bindings, global_nets)

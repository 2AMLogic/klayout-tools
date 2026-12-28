"""Signal ranges, clock layers and capacity adjustments for place-and-route."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_finite_number
from .lef_header import read_lef_header
from .pdk import PdkNotFoundError, find_pdk, lef_files
from .pdk_cells import default_variant_shipping
from .place_and_route_asap7 import RVT_LIBRARIES
from .place_and_route_base import PlaceAndRouteError

#: Per-cell-library ``set_routing_layers -signal`` range for the ``"route"``
#: stage. Same not-derivable-from-the-install, verified-not-guessed posture
#: as :data:`_CTS_BUFFER_CELLS` -- but here ORFS *does* pin the value per
#: platform, as ``MIN_ROUTING_LAYER``/``MAX_ROUTING_LAYER``:
#:
#: - ``sky130_fd_sc_hd`` -> ``met1-met5``, from
#:   ``platforms/sky130hd/config.mk`` (``MIN_ROUTING_LAYER ?= met1``,
#:   ``MAX_ROUTING_LAYER ?= met5``).
#: - ``gf180mcu_fd_sc_mcu9t5v0`` -> ``Metal2-Metal5``, from
#:   ``platforms/gf180/config.mk`` (``MIN_ROUTING_LAYER ?= Metal2``,
#:   ``MAX_ROUTING_LAYER ?= Metal5``). This range deliberately starts one
#:   layer **above** the stack's bottom routing layer, unlike sky130hd's
#:   (issue #637): this library's standard cells pin out on ``Metal1``
#:   itself (``buf_4``'s ``I``/``Z`` are both ``LAYER Metal1`` in
#:   ``lef/gf180mcu_5LM_1TM_9K_9t_sc.lef``), so ``Metal1`` is left to pin
#:   access and intra-cell/power-rail geometry rather than opened up to
#:   free signal routing. sky130hd has no equivalent constraint -- its
#:   cells pin out on ``li1``, below ``met1`` entirely (``buf_4``'s
#:   ``A``/``X`` are ``LAYER li1`` in ``lef/sky130_fd_sc_hd_merged.lef``,
#:   with only the power rails on ``met1``). The layer-name case
#:   (``Metal``, not ``met``) is that PDK's own LEF convention, confirmed
#:   against the platform tech LEF: ``lef/gf180mcu_5LM_1TM_9K_9t_tech.lef``
#:   declares ``Metal1``..``Metal5`` as its five ``TYPE ROUTING`` layers.
#:
#: ORFS is **reference data only** for both tables, never a runtime
#: dependency -- nothing in this module shells out to, reads, or requires an
#: ORFS checkout, and no ORFS file is vendored here. In particular
#: ``platforms/gf180/config.mk``'s trailing ``-include
#: $(GF180_PRIVATE_DIR)/private.mk`` (a soft include, commented "for
#: proprietary tool enablements that are not public") is irrelevant to these
#: values: every variable read above is set in the public ``config.mk``
#: itself, above that line, and each is independently corroborated against
#: the platform's own open-source LEFs (issue #637). Values above read
#: 2026-08-09 from ``The-OpenROAD-Project/OpenROAD-flow-scripts`` @ ``master``.
#:
#: ``gf180mcu_fd_sc_mcu7t5v0`` (issue #1649) shares the ``gf180mcu_fd_sc_
#: mcu9t5v0`` entry's value verbatim: ``platforms/gf180/config.mk``'s
#: ``MIN_ROUTING_LAYER ?= Metal2``/``MAX_ROUTING_LAYER ?= Metal5`` are plain,
#: un-templated values -- unlike ``TECH_LEF``/``SC_LEF``/``FILL_CELLS``/etc,
#: they do not interpolate ``$(TRACK_OPTION)``, so the platform pins the same
#: routing-layer range regardless of the ``9t``/``7t`` track option. The same
#: ``Metal1``-reserved-for-pin-access rationale above also holds for this
#: library: its own ``buf_4``'s ``I``/``Z`` are both ``LAYER Metal1`` in
#: ``libs.ref/gf180mcu_fd_sc_mcu7t5v0/lef/gf180mcu_fd_sc_mcu7t5v0.lef``
#: (gf180mcuA variant).
#:
#: ``sg13g2_stdcell`` (issue #1784) -> ``Metal2-TopMetal2``. IHP ships no
#: ORFS platform config; the source of truth is its own LibreLane platform
#: config (``libs.tech/librelane/config.tcl``, IHP-Open-PDK v0.3.0):
#: ``RT_MIN_LAYER "Metal2"`` / ``RT_MAX_LAYER "TopMetal2"`` verbatim. Same
#: "``Metal1`` reserved for pin access" rationale as both gf180mcu entries
#: above: this library's own ``buf_4``'s ``A``/``X`` pins are both ``LAYER
#: Metal1`` in the installed ``libs.ref/sg13g2_stdcell/lef/sg13g2_stdcell.lef``.
#: The upper bound reaches all the way to ``TopMetal2`` -- this stack's own
#: ``libs.ref/sg13g2_stdcell/lef/sg13g2_tech.lef`` declares exactly seven
#: routing layers (``Metal1``..``Metal5``, ``TopMetal1``, ``TopMetal2``,
#: confirmed live via ``grep '^LAYER '``), matching that same LibreLane
#: config's own ``RT_MAX_LAYER``.
#:
#: ``sg13cmos5l_stdcell`` (issue #11310) -> ``Metal2-TopMetal1``. Same
#: LibreLane-only source at IHP-Open-PDK v.0.4.0's ``ihp-sg13cmos5l/libs.
#: tech/librelane/config.tcl``: ``RT_MIN_LAYER "Metal2"`` / ``RT_MAX_LAYER
#: "TopMetal1"`` verbatim, and the same ``Metal1``-reserved-for-pin-access
#: rationale (``buf_4``'s ``A``/``X`` are ``LAYER Metal1``). The upper bound
#: stops at ``TopMetal1`` because this 5-metal stack ends there: its own
#: ``sg13cmos5l_tech.lef`` declares exactly five ``TYPE ROUTING`` layers
#: (``Metal1``..``Metal4``, ``TopMetal1``) and states ``# Removed: Via4,
#: Metal5, TopVia2, TopMetal2`` in its header.
_ROUTING_LAYER_RANGE: dict[str, str] = {
    "sky130_fd_sc_hd": "met1-met5",
    "gf180mcu_fd_sc_mcu9t5v0": "Metal2-Metal5",
    "gf180mcu_fd_sc_mcu7t5v0": "Metal2-Metal5",
    "sg13g2_stdcell": "Metal2-TopMetal2",
    "sg13cmos5l_stdcell": "Metal2-TopMetal1",
}

#: Per-cell-library **routing-layer stack**, bottom-up -- every layer the
#: platform's own tech LEF declares ``TYPE ROUTING``, in stack order (issue
#: #2473). :data:`_ROUTING_LAYER_RANGE` above names only the two endpoints of
#: the *signal* range ``set_routing_layers -signal`` opens; this table is what
#: lets :func:`_signal_routing_layers` expand that range into the concrete
#: layer set, and therefore what lets :func:`_validate_io` reject an
#: ``io.layer_h``/``io.layer_v`` naming a real routing layer the router is
#: nevertheless never allowed to route signals on.
#:
#: Why that matters (issue #2473's own root cause): a top-level pin is only
#: reachable if the router can draw *conductor of that layer* up to it.
#: ``place_pins`` will happily place a port on a below-range layer, and
#: OpenROAD then writes the port rectangle to that layer's LEF ``PIN``/
#: ``LEFPIN`` purpose -- for sky130's ``li1`` that is GDS ``67/16``, not the
#: ``67/20`` conductor an extraction deck reads -- while the actual routing
#: reaches the cell pin from above through ``mcon``. The result is a DRC-clean
#: GDS whose top-level pins do not electrically exist in ``klt extract``'s
#: output, with `klt lvs` still reporting ``"match"`` because its structural
#: comparer does not need pins. Rejecting the request is two minutes of
#: routing cheaper than discovering that downstream.
#:
#: Same verified-not-guessed posture as every other reference table in this
#: module, one source per entry:
#:
#: - ``sky130_fd_sc_hd`` -> ``li1``, ``met1``..``met5``. Verified live
#:   against a real sky130A install (volare,
#:   ``libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef``): its
#:   six ``TYPE ROUTING`` layers are ``li1``, ``met1``, ``met2``, ``met3``,
#:   ``met4``, ``met5``, declared in that order. ``li1`` sitting *below*
#:   this library's own ``MIN_ROUTING_LAYER ?= met1`` is exactly what
#:   :data:`_ROUTING_LAYER_RANGE`'s own docstring already records ("its
#:   cells pin out on ``li1``, below ``met1`` entirely").
#: - ``gf180mcu_fd_sc_mcu9t5v0``/``gf180mcu_fd_sc_mcu7t5v0`` -> ``Metal1``..
#:   ``Metal5``, from the same platform tech LEF
#:   (``lef/gf180mcu_5LM_1TM_9K_9t_tech.lef``) :data:`_ROUTING_LAYER_RANGE`
#:   already cites for declaring "``Metal1``..``Metal5`` as its five ``TYPE
#:   ROUTING`` layers", with ``Metal1`` deliberately left out of the signal
#:   range for pin access.
#: - ``sg13g2_stdcell`` -> ``Metal1``..``Metal5``, ``TopMetal1``,
#:   ``TopMetal2``, from the same ``libs.ref/sg13g2_stdcell/lef/
#:   sg13g2_tech.lef`` :data:`_ROUTING_LAYER_RANGE` already cites for
#:   declaring "exactly seven routing layers", again with ``Metal1``
#:   reserved for pin access.
#: - ``sg13cmos5l_stdcell`` -> ``Metal1``..``Metal4``, ``TopMetal1``, from
#:   ``libs.ref/sg13cmos5l_stdcell/lef/sg13cmos5l_tech.lef`` at IHP-Open-PDK
#:   v.0.4.0 (issue #11310): exactly five ``TYPE ROUTING`` layers, declared
#:   in that order; no ``Metal5``/``TopMetal2`` exists in this stack.
#:
#: A ``cell_library`` absent from this table (or whose
#: :data:`_ROUTING_LAYER_RANGE` endpoints are not both in its stack) simply
#: skips the check -- an unverified library keeps the pre-#2473 behaviour
#: rather than being rejected on a guess.
_ROUTING_LAYER_STACK: dict[str, tuple[str, ...]] = {
    # lambdapdk v0.2.17, asap7/base/apr/asap7_tech.lef (TYPE ROUTING).
    **dict.fromkeys(RVT_LIBRARIES, tuple(f"M{i}" for i in range(1, 10))),
    "sky130_fd_sc_hd": ("li1", "met1", "met2", "met3", "met4", "met5"),
    "gf180mcu_fd_sc_mcu9t5v0": (
        "Metal1",
        "Metal2",
        "Metal3",
        "Metal4",
        "Metal5",
    ),
    "gf180mcu_fd_sc_mcu7t5v0": (
        "Metal1",
        "Metal2",
        "Metal3",
        "Metal4",
        "Metal5",
    ),
    "sg13g2_stdcell": (
        "Metal1",
        "Metal2",
        "Metal3",
        "Metal4",
        "Metal5",
        "TopMetal1",
        "TopMetal2",
    ),
    "sg13cmos5l_stdcell": (
        "Metal1",
        "Metal2",
        "Metal3",
        "Metal4",
        "TopMetal1",
    ),
}

# The GF180 library entries above describe the 5LM signal-routing platform.
# For batch preflight without a local tech LEF, only a pinned variant tells
# us which of those metals the worker will have.
_GF180_METAL_COUNT = {"gf180mcuA": 3, "gf180mcuB": 4, "gf180mcuC": 5, "gf180mcuD": 5}


def _signal_layer_range(
    cell_library: str, library: dict[str, Any] | None
) -> str | None:
    """The ``"<low>-<high>"`` range ``set_routing_layers -signal`` opens: a
    validated ``request.library.route_layers`` (issues #4127, #4802) if given,
    else the built-in per-library range, else ``None``."""

    if library is not None and "route_layers" in library:
        return library["route_layers"]
    return _ROUTING_LAYER_RANGE.get(cell_library)


def _required_signal_layer_range(
    cell_library: str, library: dict[str, Any] | None
) -> str:
    """The range ``set_routing_layers -signal`` opens for a library the
    request validation has already established is known: ``request.library.
    route_layers`` when given, else the built-in range. Unlike
    :func:`_signal_layer_range` an unverified library raises here -- a hard
    failure rather than a silent ``None``, kept for the two emitters that
    would otherwise each repeat this lookup (the route stage, `--eco`)."""
    if library is not None and "route_layers" in library:
        return library["route_layers"]
    return _ROUTING_LAYER_RANGE[cell_library]


def _signal_routing_layers(
    cell_library: str, library: dict[str, Any] | None = None
) -> tuple[str, ...] | None:
    """Expand :data:`_ROUTING_LAYER_RANGE`'s ``"<low>-<high>"`` endpoints for
    ``cell_library`` into the concrete, ordered set of layers
    ``set_routing_layers -signal`` actually opens for signal routing (issue
    #2473), using :data:`_ROUTING_LAYER_STACK` for the stack order.

    A ``request.library.route_layers`` cap overrides the built-in range (#4802).

    ``None`` -- meaning "no opinion, skip any check built on this" -- when
    either table has no entry for this library, or when the range's own
    endpoints are not both present in the stack (a table drift this function
    refuses to paper over by guessing). Never raises: this is a *narrowing*
    guard's input, and an unverified library must keep behaving exactly as it
    did before the guard existed.
    """

    stack = _ROUTING_LAYER_STACK.get(cell_library)
    layer_range = _signal_layer_range(cell_library, library)
    if stack is None or layer_range is None:
        return None
    low, _, high = layer_range.partition("-")
    if low not in stack or high not in stack:
        return None
    low_index = stack.index(low)
    high_index = stack.index(high)
    if low_index > high_index:
        return None
    return stack[low_index : high_index + 1]


# A dash separates endpoints in OpenROAD's grammar. Only literal Tcl words
# are accepted, including for a custom stack that the batch worker resolves.
_LAYER = r"[A-Za-z0-9_][A-Za-z0-9_.]*"
_RANGE = re.compile(rf"{_LAYER}-{_LAYER}")
_LAYER_OR_RANGE = re.compile(rf"{_LAYER}(?:-{_LAYER})?")


def _selected_layers(
    selector: str, stack: tuple[str, ...], field: str
) -> tuple[str, ...]:
    low, _, high = selector.partition("-")
    high = high or low
    for layer in (low, high):
        if layer not in stack:
            raise PlaceAndRouteError(
                f"request.{field}: unknown routing layer '{layer}' "
                f"(bottom to top: {', '.join(stack)})"
            )
    start, end = stack.index(low), stack.index(high)
    if start > end:
        raise PlaceAndRouteError(f"request.{field}: reversed layer range '{selector}'")
    return stack[start : end + 1]


def _installed_routing_stack(
    cell_library: str, corner: str, variant: str | None, root: str | None
) -> tuple[str, ...]:
    # Use the same install selection as liberty resolution, including its
    # fallback to the variant that actually ships this cell library.
    info = default_variant_shipping(
        cell_library, find_pdk(variant=variant, root=root), variant, root
    )
    lefs = lef_files(
        cell_library, variant=info["variant"], root=info["root"], corner=corner
    )
    tech_lef = lefs["tech_lef"]
    if tech_lef is None:
        raise PdkNotFoundError(f"no {corner} tech LEF for '{cell_library}'")
    return _tech_lef_routing_stack(tech_lef)


def _tech_lef_routing_stack(tech_lef: str) -> tuple[str, ...]:
    """``tech_lef``'s ``TYPE ROUTING`` layers, bottom to top (the order the
    LEF declares them in). Raises :class:`OSError` if it cannot be read."""
    layers = read_lef_header(tech_lef, sort_layers=False)["layers"]
    return tuple(layer["name"] for layer in layers if layer["type"] == "ROUTING")


def _pdn_routing_stack(tech_lef: str) -> tuple[str, ...]:
    """The routing-layer order a macro PDN connect reads "above" from. ``()``
    when the tech LEF cannot be read, which the macro grid emitter turns into
    a named error if it needs the order."""
    try:
        return _tech_lef_routing_stack(tech_lef)
    except OSError:
        return ()


def _lowest_strap_above(
    lower: str, strap_layers: list[str], routing_stack: tuple[str, ...]
) -> str | None:
    """The lowest strap layer stacked above ``lower``, a macro P/G layer that
    is not itself a strap layer (issue #4703): only the *upper* layer of
    ``add_pdn_connect`` must carry a core strap. "Above" is position in
    ``routing_stack`` (bottom to top), never the layer's name (issue #11123:
    sg13g2's ``TopMetal1`` sits above ``Metal5``). ``None`` when ``lower`` is
    not in the stack or no strap lies above it."""
    if lower not in routing_stack:
        return None
    higher = routing_stack[routing_stack.index(lower) + 1 :]
    return next((layer for layer in higher if layer in strap_layers), None)


@dataclass(frozen=True)
class RouteLayerSettings:
    """Opt-in OpenROAD clock range and fractional capacity reductions."""

    clock: str | None = None
    adjustments: tuple[tuple[str, float], ...] = ()

    @classmethod
    def from_request(cls, request: dict[str, Any]) -> RouteLayerSettings:
        clock = request.get("route_clock_layers")
        if "route_clock_layers" in request and (
            not isinstance(clock, str) or not _RANGE.fullmatch(clock)
        ):
            raise PlaceAndRouteError(
                "request.route_clock_layers must be a low-high layer range"
            )
        raw = request.get("route_layer_adjustments", {})
        if not isinstance(raw, dict):
            raise PlaceAndRouteError(
                "request.route_layer_adjustments must be a JSON object"
            )
        adjustments = []
        for selector, value in raw.items():
            if not isinstance(selector, str) or not _LAYER_OR_RANGE.fullmatch(selector):
                raise PlaceAndRouteError(
                    "request.route_layer_adjustments: expected a layer or low-high "
                    f"range, got {selector!r}"
                )
            if not is_finite_number(value) or not 0 <= value <= 1:
                raise PlaceAndRouteError(
                    f"request.route_layer_adjustments[{selector!r}] must be a "
                    "finite number in [0, 1]"
                )
            adjustments.append((selector, float(value)))
        return cls(clock, tuple(sorted(adjustments)))

    def _check_stack(self, stack: tuple[str, ...]) -> None:
        if self.clock:
            _selected_layers(self.clock, stack, "route_clock_layers")
        covered: set[str] = set()
        for selector, _ in self.adjustments:
            layers = _selected_layers(selector, stack, "route_layer_adjustments")
            overlap = covered.intersection(layers)
            if overlap:
                raise PlaceAndRouteError(
                    "request.route_layer_adjustments: overlapping adjustments on "
                    + ", ".join(sorted(overlap))
                )
            covered.update(layers)

    def validate_stack(
        self,
        cell_library: str,
        interconnect_corner: str,
        *,
        variant: str | None,
        root: str | None,
        defer_missing_tech: bool,
    ) -> None:
        if not (self.clock or self.adjustments):
            return
        field = "route_clock_layers" if self.clock else "route_layer_adjustments"
        stack = _routing_stack_for_check(
            cell_library,
            interconnect_corner,
            field=field,
            variant=variant,
            root=root,
            defer_missing_tech=defer_missing_tech,
        )
        if stack is not None:
            self._check_stack(stack)

    def script_lines(self, signal_range: str) -> list[str]:
        line = f"set_routing_layers -signal {signal_range}"
        if self.clock:
            line += f" -clock {self.clock}"
        return [line] + [
            f"set_global_routing_layer_adjustment {selector} {value}"
            for selector, value in self.adjustments
        ]

    def applied_fields(self, signal_range: str | None) -> dict[str, Any]:
        """Report the resolved signal range and any additional route controls."""
        fields: dict[str, Any] = {"signal_layers": signal_range}
        if self.clock:
            fields["route_clock_layers"] = self.clock
        if self.adjustments:
            fields["route_layer_adjustments"] = dict(self.adjustments)
        return fields


def _routing_stack_for_check(
    cell_library: str,
    interconnect_corner: str,
    *,
    field: str,
    variant: str | None,
    root: str | None,
    defer_missing_tech: bool,
) -> tuple[str, ...] | None:
    """The routing-layer stack a request's layer names are checked against,
    or ``None`` when no check can be made.

    :data:`_ROUTING_LAYER_STACK` settles a library it knows, except gf180mcu:
    that platform's metal count follows the installed variant, so its tech LEF
    is read like any other library's. When the tech LEF cannot be read and
    ``defer_missing_tech`` is set (a batch submitter without the PDK), only
    gf180mcu's variant-selected prefix stands in; otherwise no check is made
    and the worker that has the PDK makes it. ``request.{field}`` names the
    request in every error.
    """
    reference = _ROUTING_LAYER_STACK.get(cell_library)
    if reference is not None and not cell_library.startswith("gf180mcu_"):
        return reference
    try:
        stack = _installed_routing_stack(
            cell_library, interconnect_corner, variant, root
        )
    except (OSError, PdkNotFoundError) as exc:
        if not defer_missing_tech:
            raise PlaceAndRouteError(
                f"request.{field}: cannot read tech LEF for '{cell_library}': {exc}"
            ) from exc
        depth = _GF180_METAL_COUNT.get(variant or "")
        if reference is None or depth is None:
            return None
        stack = reference[:depth]
    if not stack:
        raise PlaceAndRouteError(
            f"request.{field}: no routing layers in tech LEF for '{cell_library}'"
        )
    return stack


def layer_has_rc(tech_lef: str, layer: str) -> bool:
    """``True`` unless ``tech_lef`` is readable and its ``layer`` states no
    ``RESISTANCE RPERSQ`` (an unreadable LEF is not this check's to report).

    Moved here from ``place_and_route.py`` (issue #11291, that file's size
    ratchet) beside the other tech-LEF layer readers; that module still
    imports it under its historical ``_layer_has_rc`` name.
    """
    try:
        header = read_lef_header(tech_lef)
    except Exception:
        return True
    for entry in header["layers"]:
        if entry["name"] == layer:
            return entry["resistance_rpersq"] is not None
    return True

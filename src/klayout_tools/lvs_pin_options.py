"""Pin anchoring defaults and inline-extraction pin options for LVS.

The inline-extraction restrictions of :func:`klayout_tools.lvs.run_lvs`
-- ``layout.top_cell_pins``/``declared_pins``/``pin_source_cells``/
``rename_declared_pins`` (issue #8203) and ``layout.label_scope`` (issue
#9298) -- parsed, echoed and replayed.

Split out of ``lvs.py`` so the per-file size ratchet holds. Each option
decides which nets become top-level pins, so a report produced under one
carries ``counts.pins.*`` the unrestricted extraction never reproduces: the
response echoes the resolved option (``_LayoutPinOptions.echo``) and
``klt lvs --check --rerun`` rebuilds the request from it
(:func:`_layout_pin_options_replay`). Before the echo, ``--rerun`` rebuilt
every one of them at its default and reported the pin-count difference as
drift on every such report. Imports ``LvsError`` from ``lvs_base`` and the
scope constant from ``extract_label_scope`` only, so ``lvs.py`` can import
this module at module level (the same direction ``lvs_supply``/``lvs_timeout``
take).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .extract_label_scope import LABEL_SCOPE_TOP
from .lvs_base import LvsError

#: The response fields :func:`_layout_pin_options_echo` may emit, each the
#: ``request.layout`` key of the same name.
PIN_OPTION_KEYS = (
    "top_cell_pins",
    "declared_pins",
    "pin_source_cells",
    "rename_declared_pins",
    "label_scope",
)


@dataclass(frozen=True)
class _LayoutPinOptions:
    """The resolved pin restrictions ``_resolve_layout`` forwards to inline
    extraction, plus ``echo`` -- the response fields that record them."""

    top_cell_pins_only: bool
    declared_pins: frozenset[str] | None
    pin_source_cells: frozenset[str] | None
    rename_declared_pins: bool
    label_scope: str | None
    echo: dict[str, Any]


def _anchor_top_level_pins_enabled(requested: bool | None, reference_form: str) -> bool:
    """Whether top-level pin anchoring runs (issue #2692).

    ``requested`` is ``options.anchor_top_level_pins`` as parsed by
    :func:`_parse_anchor_top_level_pins` (``None`` when the caller omitted
    it). Omitted means **on for** ``reference.form:
    "gate-level-verilog"`` and **off for every other form** -- the one form
    whose reference netlist is generated from the very DEF/Verilog the
    layout's own pin names come from, so a pin name shared by both sides
    names the same boundary node by construction and anchoring it is sound
    without the caller having to say so. Every other form's reference is
    arbitrary SPICE whose pin names are only conventionally related to the
    layout's (a hand-authored schematic may legitimately spell a boundary
    node differently on each side), so there anchoring stays opt-in.
    """
    if requested is not None:
        return requested
    return reference_form == "gate-level-verilog"


def _parse_layout_label_scope(layout_spec: Mapping[str, Any]) -> str | None:
    """``request.layout.label_scope`` (issue #9298): ``"top"`` names layout
    nets from the labels drawn directly in the top cell only -- inline
    extraction is flat, so a label inside an instanced sub-cell otherwise
    lands on whatever parent net touches it and joins its string onto the
    net's name. ``None`` when the field is absent or ``null``.

    The same three rules ``layout.label_layers`` follows: a value that is not
    the string ``"top"`` is a clean request error rather than a silent
    default; the pre-extracted ``layout.netlist`` shape is rejected outright,
    its net names having been fixed when it was extracted; and inline
    extraction needs ``layout.deck``. Also called from ``_parse_lvs_run_options``
    for every request shape, so that rejection fires before the four fields
    above are silently ignored on the pre-extracted shape.
    """
    value = layout_spec.get("label_scope")
    if value is None:
        return None
    if not isinstance(value, str) or value != LABEL_SCOPE_TOP:
        raise LvsError(
            "request.layout.label_scope must be the string 'top' -- only "
            "labels drawn directly in the top cell name a net -- or omitted "
            f"for the default recursive policy (got {value!r})"
        )
    if "netlist" in layout_spec:
        raise LvsError(
            "request.layout.label_scope applies only to inline extraction "
            "(request.layout.file + request.layout.deck): a pre-extracted "
            "request.layout.netlist already carries its net names and cannot "
            "be re-read from a narrower label scope -- re-extract it with "
            "`klt extract --label-scope top`, or give request.layout.file instead"
        )
    if not layout_spec.get("deck"):
        raise LvsError("request.layout.label_scope requires request.layout.deck")
    return LABEL_SCOPE_TOP


def _parse_layout_rename_declared_pins(layout_spec: Mapping[str, Any]) -> bool:
    """Resolve ``request.layout.rename_declared_pins`` (issue #2854);
    default ``False``.

    A non-boolean is a clean request error, the same convention
    ``layout.top_cell_pins``'s bool coercion and every option parser in this
    module follow. An explicit ``true`` with no ``layout.declared_pins`` is
    rejected rather than silently ignored: there is no declared set to
    rename *to* (this request shape has no ``--def-pins`` equivalent), and
    silently extracting an unrenameable netlist would defeat the option's
    whole purpose -- canonical pin names for
    ``options.anchor_top_level_pins`` to anchor against a reference.

    Called only for the inline-extraction (``layout.file``) shape; a
    pre-extracted ``layout.netlist``'s pins are already fixed, so the field
    is silently ignored there exactly as ``top_cell_pins``/
    ``declared_pins`` are.
    """
    value = layout_spec.get("rename_declared_pins", False)
    if not isinstance(value, bool):
        raise LvsError(
            "request.layout.rename_declared_pins must be a boolean -- true "
            "to rename each promoted pin net whose component labels contain "
            "exactly one declared_pins name to that name, false (the "
            "default) to keep KLayout's joined multi-label net names"
        )
    if value and "declared_pins" not in layout_spec and "def_pins" not in layout_spec:
        raise LvsError(
            "request.layout.rename_declared_pins requires "
            "request.layout.declared_pins or request.layout.def_pins -- there "
            "is no declared pin set to rename to"
        )
    return value


def _layout_pin_options_echo(
    top_cell_pins_only: bool,
    declared_pins: frozenset[str] | None,
    pin_source_cells: frozenset[str] | None,
    rename_declared_pins: bool,
    label_scope: str | None = None,
    *,
    echo_top_cell_pins_false: bool = False,
) -> dict[str, Any]:
    """The response's ``top_cell_pins``/``declared_pins``/``pin_source_cells``/
    ``rename_declared_pins`` fields (issue #8203) and ``label_scope`` (issue
    #9298), or ``{}`` when the request set none of them.

    Each key is emitted only when the option is on, never as its default, so
    every report from a request without it -- and every report committed
    before the echo existed -- stays byte-identical. ``top_cell_pins`` echoes
    the *resolved* boolean (the request field is bool-coerced), so the replay
    writes back a real ``true`` (or ``false`` when explicitly opted out on the
    netgen engine, issue #9875); the two sets are echoed sorted, so the report
    does not depend on request order. :func:`_layout_pin_options_replay` reads
    them back.
    """
    echo: dict[str, Any] = {}
    if top_cell_pins_only:
        echo["top_cell_pins"] = True
    elif echo_top_cell_pins_false:
        echo["top_cell_pins"] = False
    if declared_pins:
        echo["declared_pins"] = sorted(declared_pins)
    if pin_source_cells:
        echo["pin_source_cells"] = sorted(pin_source_cells)
    if rename_declared_pins:
        echo["rename_declared_pins"] = True
    if label_scope is not None:
        echo["label_scope"] = label_scope
    return echo


def parse_layout_pin_options(
    layout_spec: Mapping[str, Any], *, engine: str = "klayout"
) -> _LayoutPinOptions:
    """Resolve the pin restrictions of an inline-extraction request, in
    the order ``_resolve_layout`` always evaluated them.

    Only the ``layout.file`` shape calls this: a pre-extracted
    ``layout.netlist``'s pins are already fixed, so the four boolean/list
    fields are silently ignored there (and nothing is echoed for that shape).
    ``label_scope`` never reaches that fallback on the pre-extracted shape:
    ``_parse_lvs_run_options`` has already rejected it there.
    """
    declared_pins_spec = layout_spec.get("declared_pins")
    declared_pins: frozenset[str] | None = None
    if declared_pins_spec is not None:
        if not isinstance(declared_pins_spec, list) or not all(
            isinstance(name, str) for name in declared_pins_spec
        ):
            raise LvsError(
                "request.layout.declared_pins must be a list of net name strings"
            )
        declared_pins = frozenset(declared_pins_spec)
        if not declared_pins:
            raise LvsError(
                "request.layout.declared_pins must not be empty when given "
                "-- omit the field entirely to keep every named net promoted"
            )

    pin_source_cells_spec = layout_spec.get("pin_source_cells")
    pin_source_cells: frozenset[str] | None = None
    if pin_source_cells_spec is not None:
        if not isinstance(pin_source_cells_spec, list) or not all(
            isinstance(name, str) for name in pin_source_cells_spec
        ):
            raise LvsError(
                "request.layout.pin_source_cells must be a list of cell name strings"
            )
        pin_source_cells = frozenset(pin_source_cells_spec)
        if not pin_source_cells:
            raise LvsError(
                "request.layout.pin_source_cells must not be empty when "
                "given -- omit the field entirely to skip this "
                "reconciliation"
            )

    rename_declared_pins = _parse_layout_rename_declared_pins(layout_spec)
    label_scope = _parse_layout_label_scope(layout_spec)
    raw_top_cell_pins = layout_spec.get("top_cell_pins")
    netgen_default_applies = (
        engine == "netgen"
        and declared_pins is None
        and pin_source_cells is None
        and layout_spec.get("def_pins") is None
        and label_scope is None
    )
    if raw_top_cell_pins is None:
        top_cell_pins_only = netgen_default_applies
        echo_top_cell_pins_false = False
    else:
        top_cell_pins_only = bool(raw_top_cell_pins)
        echo_top_cell_pins_false = not top_cell_pins_only and netgen_default_applies
    return _LayoutPinOptions(
        top_cell_pins_only=top_cell_pins_only,
        declared_pins=declared_pins,
        pin_source_cells=pin_source_cells,
        rename_declared_pins=rename_declared_pins,
        label_scope=label_scope,
        echo=_layout_pin_options_echo(
            top_cell_pins_only,
            declared_pins,
            pin_source_cells,
            rename_declared_pins,
            label_scope,
            echo_top_cell_pins_false=echo_top_cell_pins_false,
        ),
    )


def _layout_pin_options_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """The ``request.layout`` keys that rebuild a committed report's
    ``top_cell_pins``/``declared_pins``/``pin_source_cells``/
    ``rename_declared_pins`` echo (issue #8203) and ``label_scope`` echo
    (issue #9298). A Netgen report with no ``top_cell_pins`` echo used
    unrestricted promotion or another recorded restriction. Explicitly
    disable the new default when reconstructing that request."""
    replay = {
        key: committed[key] for key in PIN_OPTION_KEYS if committed.get(key) is not None
    }
    if committed.get("engine") == "netgen":
        replay.setdefault("top_cell_pins", False)
    return replay

"""The inline-extraction pin restrictions of :func:`klayout_tools.lvs.run_lvs`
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
) -> dict[str, Any]:
    """The response's ``top_cell_pins``/``declared_pins``/``pin_source_cells``/
    ``rename_declared_pins`` fields (issue #8203) and ``label_scope`` (issue
    #9298), or ``{}`` when the request set none of them.

    Each key is emitted only when the option is on, never as its default, so
    every report from a request without it -- and every report committed
    before the echo existed -- stays byte-identical. ``top_cell_pins`` echoes
    the *resolved* boolean (the request field is bool-coerced), so the replay
    writes back a real ``true``; the two sets are echoed sorted, so the report
    does not depend on request order. :func:`_layout_pin_options_replay` reads
    them back.
    """
    echo: dict[str, Any] = {}
    if top_cell_pins_only:
        echo["top_cell_pins"] = True
    if declared_pins:
        echo["declared_pins"] = sorted(declared_pins)
    if pin_source_cells:
        echo["pin_source_cells"] = sorted(pin_source_cells)
    if rename_declared_pins:
        echo["rename_declared_pins"] = True
    if label_scope is not None:
        echo["label_scope"] = label_scope
    return echo


def parse_layout_pin_options(layout_spec: Mapping[str, Any]) -> _LayoutPinOptions:
    """Resolve the pin restrictions of an inline-extraction request, in
    the order ``_resolve_layout`` always evaluated them.

    Only the ``layout.file`` shape calls this: a pre-extracted
    ``layout.netlist``'s pins are already fixed, so the four boolean/list
    fields are silently ignored there (and nothing is echoed for that shape).
    ``label_scope`` never reaches that fallback on the pre-extracted shape:
    ``_parse_lvs_run_options`` has already rejected it there.
    """
    # Issue #291: `top_cell_pins` keeps nets named only by a label inside an
    # instanced sub-cell internal, instead of promoting them to top-level
    # pins the reference netlist would then have to declare as ports. LVS is
    # topological, so the emitted extraction warning is not surfaced here
    # (the flag is the fix); the pin counts simply match without polluting
    # the reference interface.
    top_cell_pins_only = bool(layout_spec.get("top_cell_pins", False))

    # Issue #514: `declared_pins` is the per-*net* analogue of
    # `top_cell_pins` above -- every promoted pin not named in this set
    # is demoted back to an internal net (it keeps its name). Naming an
    # internal node of a lumped schematic device (e.g. one tap of a
    # metal-option ladder) for documentation no longer promotes it to a
    # pin `options.combine_devices` cannot fold through.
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

    # Issue #1513: `pin_source_cells` is the *positional* counterpart to
    # `declared_pins` above -- a set of cell names whose own drawn
    # pin-name labels (anywhere in the hierarchy, at any depth) are
    # resolved to their real net by probing each label's own position,
    # not by matching a promoted net's string. See `klt extract
    # --pin-source-cells`'s own docstring (`extract.py`) for the full
    # rationale (a `klt gen-compose`d assembly with no governing
    # top-level DEF, where neither `top_cell_pins`/`declared_pins`'s
    # per-cell-depth/per-net-string matching can cleanly isolate the
    # design's own genuine top-level ports).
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

    # Issue #2854: `request.layout.rename_declared_pins` renames each
    # surviving promoted pin net to its declared name, so
    # `options.anchor_top_level_pins` (#2692) can pair it with a
    # same-named reference pin even when the boundary conductor carries
    # extra drawn labels. Validated by its own helper (bool shape,
    # requires `declared_pins`).
    rename_declared_pins = _parse_layout_rename_declared_pins(layout_spec)

    # Issue #9298: `label_scope` narrows which labels may name a net before
    # any promotion runs -- the one restriction that changes the *names*,
    # not just which named nets become pins.
    label_scope = _parse_layout_label_scope(layout_spec)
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
        ),
    )


def _layout_pin_options_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """The ``request.layout`` keys that rebuild a committed report's
    ``top_cell_pins``/``declared_pins``/``pin_source_cells``/
    ``rename_declared_pins`` echo (issue #8203) and ``label_scope`` echo
    (issue #9298), or ``{}`` for a report without any of them (no option
    set, or committed before the echo existed -- those replay unrestricted,
    best-effort, exactly as before). Passed
    through verbatim, so a malformed recorded value is rejected by the
    request parsers on replay rather than silently becoming a different,
    valid request."""
    replay: dict[str, Any] = {}
    for key in PIN_OPTION_KEYS:
        if committed.get(key) is not None:
            replay[key] = committed[key]
    return replay

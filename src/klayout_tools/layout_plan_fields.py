"""Request-field helpers split out of ``layout_plan.py`` to keep it under its
file-size ceiling: the scalar and placement request fields (``netlist``,
``pdk``, ``rows``, ``abutment``, ``options``) and the group-level tap/ring
``net`` for ``device_groups[]`` (#5095) -- shape check, reference check against
the netlist digest, and plan echo. ``device_groups[]`` itself lives in
:mod:`klayout_tools.layout_plan_groups`.

Every parser here keeps the exit-code split documented in
:mod:`klayout_tools.layout_plan` ("Exit-code trichotomy"): a malformed
document raises :class:`~klayout_tools.layout_plan.LayoutPlanUsageError`, an
unresolved ``device_groups[].id`` reference raises
:class:`~klayout_tools.layout_plan.LayoutPlanError`. Both classes are imported
inside the functions that raise them, because ``layout_plan`` imports this
module at load time.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_number

#: ``request.netlist.form`` values -- identical to ``lvs.py``'s own
#: ``_REFERENCE_FORMS``, since a plan's netlist ingestion resolves through
#: the exact same ``klt lvs`` reference-side reader (see the
#: :mod:`klayout_tools.layout_plan` module docstring).
_NETLIST_FORMS = ("plain-element", "subckt-call")

#: Allowed keys in ``request.pdk`` -- mirrors
#: ``klayout_tools.gen_compose._ALLOWED_PDK_KEYS`` (spike section 2): an
#: unrecognised key (e.g. ``name``, a plausible typo for ``variant``) is a
#: usage error rather than a silent fallback to ``$PDK``/the default search
#: order.
_ALLOWED_PDK_KEYS = {"variant", "root"}

#: Allowed keys in ``request.netlist`` -- the same ``path``/``top``/``form``/
#: ``deck``/``device_map`` shape ``klt lvs``'s ``request.reference`` already
#: accepts (issue #1163): an unrecognised key is a usage error rather than a
#: silent drop, mirroring :data:`_ALLOWED_PDK_KEYS`.
_ALLOWED_NETLIST_KEYS = {"path", "top", "form", "deck", "device_map"}

#: ``rows[].align`` values (spike section 2 field table).
_ROW_ALIGN_VALUES = frozenset({"bottom", "center", "top"})

#: ``abutment[].edge`` values (spike section 2 field table).
_ABUTMENT_EDGES = frozenset({"top", "bottom", "left", "right"})


def parse_netlist(raw: Any) -> dict[str, Any]:
    from .layout_plan import LayoutPlanUsageError

    if not isinstance(raw, dict):
        raise LayoutPlanUsageError("request.netlist must be a JSON object")

    unknown = set(raw) - _ALLOWED_NETLIST_KEYS
    if unknown:
        allowed = ", ".join(sorted(_ALLOWED_NETLIST_KEYS))
        raise LayoutPlanUsageError(
            "request.netlist has unknown field(s): "
            f"{', '.join(sorted(unknown))} -- allowed: {allowed}"
        )

    path = raw.get("path")
    if not isinstance(path, str) or not path:
        raise LayoutPlanUsageError(
            "request.netlist.path is required and must be a non-empty string"
        )

    top = raw.get("top")
    if top is not None and (not isinstance(top, str) or not top):
        raise LayoutPlanUsageError(
            "request.netlist.top must be a non-empty string when given"
        )

    form = raw.get("form", "plain-element")
    if form not in _NETLIST_FORMS:
        allowed = ", ".join(repr(f) for f in _NETLIST_FORMS)
        raise LayoutPlanUsageError(f"request.netlist.form must be one of {allowed}")

    deck = raw.get("deck")
    if deck is not None and (not isinstance(deck, str) or not deck):
        raise LayoutPlanUsageError(
            "request.netlist.deck must be a non-empty string when given"
        )

    device_map = raw.get("device_map")
    if device_map is not None and not isinstance(device_map, dict):
        raise LayoutPlanUsageError("request.netlist.device_map must be a JSON object")

    return {
        "path": path,
        "top": top,
        "form": form,
        "deck": deck,
        "device_map": device_map,
    }


def parse_pdk(raw: Any) -> dict[str, Any]:
    from .layout_plan import LayoutPlanUsageError

    if raw is None:
        return {"variant": None, "root": None}
    if not isinstance(raw, dict):
        raise LayoutPlanUsageError("request.pdk must be a JSON object")

    unknown = set(raw) - _ALLOWED_PDK_KEYS
    if unknown:
        allowed = ", ".join(sorted(_ALLOWED_PDK_KEYS))
        raise LayoutPlanUsageError(
            "request.pdk has unknown field(s): "
            f"{', '.join(sorted(unknown))} -- allowed: {allowed}"
        )

    variant = raw.get("variant")
    if variant is not None and not isinstance(variant, str):
        raise LayoutPlanUsageError("request.pdk.variant must be a string when given")
    root = raw.get("root")
    if root is not None and not isinstance(root, str):
        raise LayoutPlanUsageError("request.pdk.root must be a string when given")

    return {"variant": variant, "root": root}


def _parse_nonneg_number(value: Any, where: str) -> float:
    """``value`` as a ``float`` >= 0; ``where`` is the full dotted field path
    (e.g. ``request.rows[0].spacing_um``) the error messages name."""
    from .layout_plan import LayoutPlanUsageError

    if not is_number(value):
        raise LayoutPlanUsageError(f"{where} must be a number")
    number = float(value)
    if number < 0:
        raise LayoutPlanUsageError(f"{where} must be >= 0")
    return number


def _parse_row(raw_row: Any, where: str, group_ids: set[str]) -> dict[str, Any]:
    from .layout_plan import LayoutPlanError, LayoutPlanUsageError

    if not isinstance(raw_row, dict):
        raise LayoutPlanUsageError(f"{where} must be a JSON object")

    order = raw_row.get("order")
    if (
        not isinstance(order, list)
        or not order
        or not all(isinstance(o, str) and o for o in order)
    ):
        raise LayoutPlanUsageError(
            f"{where}.order must be a non-empty array of strings"
        )

    # ``spacing_um`` (issue #8613): the horizontal gap between adjacent
    # groups in this row. An *absent* key or an explicit ``null`` (the
    # default -- distinct from ``0.0``, which forces a flush row) parses to
    # ``None``, asking Phase C to derive each pair's gap from the two groups'
    # own declared clearance, the horizontal twin of the ``margin_um``
    # default below -- see ``layout_plan_execute._resolve_placement``. The
    # normalized plan echoes that default as ``spacing_um: null`` (#8660), so
    # accepting ``null`` here keeps a response's ``rows`` re-submittable as a
    # request, exactly as ``margin_um`` already is.
    spacing_um = raw_row.get("spacing_um")
    if spacing_um is not None:
        spacing_um = _parse_nonneg_number(spacing_um, f"{where}.spacing_um")

    align = raw_row.get("align", "bottom")
    if align not in _ROW_ALIGN_VALUES:
        allowed = ", ".join(sorted(_ROW_ALIGN_VALUES))
        raise LayoutPlanUsageError(f"{where}.align must be one of {allowed}")

    # ``margin_um`` (issue #1170): the vertical gap between this row and
    # the previous row (ignored for the first row). ``None`` (the
    # default -- distinct from ``0.0``, which forces a flush stack) asks
    # Phase C to derive it automatically from the two adjacent rows' own
    # declared ``drc_hints.min_spacing_um`` -- see
    # ``layout_plan_execute._resolve_placement``.
    margin_um = raw_row.get("margin_um")
    if margin_um is not None:
        margin_um = _parse_nonneg_number(margin_um, f"{where}.margin_um")

    for group_id in order:
        if group_id not in group_ids:
            raise LayoutPlanError(
                f"{where}.order references unknown device_groups id '{group_id}'"
            )

    return {
        "order": order,
        "spacing_um": spacing_um,
        "align": align,
        "margin_um": margin_um,
    }


def parse_rows(raw: Any, group_ids: set[str]) -> list[dict[str, Any]]:
    from .layout_plan import LayoutPlanUsageError

    if raw is None:
        return []
    if not isinstance(raw, list):
        raise LayoutPlanUsageError("request.rows must be an array")

    return [
        _parse_row(raw_row, f"request.rows[{index}]", group_ids)
        for index, raw_row in enumerate(raw)
    ]


def _parse_abutment_entry(
    raw_entry: Any, where: str, group_ids: set[str]
) -> dict[str, Any]:
    from .layout_plan import LayoutPlanError, LayoutPlanUsageError

    if not isinstance(raw_entry, dict):
        raise LayoutPlanUsageError(f"{where} must be a JSON object")

    a = raw_entry.get("a")
    b = raw_entry.get("b")
    if not isinstance(a, str) or not a or not isinstance(b, str) or not b:
        raise LayoutPlanUsageError(f"{where} must have non-empty string 'a'/'b' fields")

    edge = raw_entry.get("edge")
    if edge not in _ABUTMENT_EDGES:
        allowed = ", ".join(sorted(_ABUTMENT_EDGES))
        raise LayoutPlanUsageError(f"{where}.edge must be one of {allowed}")

    gap_um = _parse_nonneg_number(raw_entry.get("gap_um", 0.0), f"{where}.gap_um")

    # Reference checks: does each side actually name a declared group,
    # and -- the one "geometrically plausible" structural check this
    # phase can make without any group's real (not-yet-generated) shape
    # -- is it two *different* groups (see the ``layout_plan`` module
    # docstring; full shape-class consistency is deferred to Phase C/E).
    if a not in group_ids:
        raise LayoutPlanError(f"{where}.a references unknown device_groups id '{a}'")
    if b not in group_ids:
        raise LayoutPlanError(f"{where}.b references unknown device_groups id '{b}'")
    if a == b:
        raise LayoutPlanError(
            f"{where} references the same device_groups id ('{a}') for "
            "both 'a' and 'b' -- a group cannot abut itself"
        )

    return {"a": a, "b": b, "edge": edge, "gap_um": gap_um}


def parse_abutment(raw: Any, group_ids: set[str]) -> list[dict[str, Any]]:
    from .layout_plan import LayoutPlanUsageError

    if raw is None:
        return []
    if not isinstance(raw, list):
        raise LayoutPlanUsageError("request.abutment must be an array")

    return [
        _parse_abutment_entry(raw_entry, f"request.abutment[{index}]", group_ids)
        for index, raw_entry in enumerate(raw)
    ]


def parse_group_net(raw_group: dict[str, Any], entry_where: str) -> dict[str, str]:
    """Shape-check the optional ``net``; ``{}`` when absent, else ``{"net": n}``."""
    net = raw_group.get("net")
    if net is None:
        return {}
    if not isinstance(net, str) or not net:
        from .layout_plan import LayoutPlanUsageError

        raise LayoutPlanUsageError(
            f"{entry_where}.net must be a non-empty string when given"
        )
    return {"net": net}


def net_echo(group: dict[str, Any]) -> dict[str, str]:
    """The plan-echo fragment: ``net`` only when declared (additive)."""
    return {"net": group["net"]} if "net" in group else {}


def validate_group_nets(groups: list[dict[str, Any]], digest_nets: Any) -> None:
    """Require distinct digest net keys and resolve each guard ring's net."""
    from .layout_plan import LayoutPlanError

    names: set[str] = set()
    for entry in digest_nets if isinstance(digest_nets, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        name = entry["name"]
        if name in names:
            raise LayoutPlanError(
                f"ambiguous canonical net name '{name}' in the netlist digest: "
                "distinct nets must have distinct connectivity and routing keys"
            )
        names.add(name)
    for group in groups:
        if "net" not in group:
            continue
        where = f"request.device_groups (id '{group['id']}')"
        if group["generator"] != "guard_ring":
            raise LayoutPlanError(
                f"{where}.net is only supported on a 'guard_ring' group, "
                f"not generator '{group['generator']}'"
            )
        if group["net"] not in names:
            raise LayoutPlanError(
                f"{where}.net '{group['net']}' does not resolve against the "
                "ingested netlist digest's nets"
            )


def parse_options(raw: Any) -> dict[str, Any]:
    from .layout_plan import LayoutPlanUsageError

    if raw is None:
        return {"cell_name": None, "output": None}
    if not isinstance(raw, dict):
        raise LayoutPlanUsageError("request.options must be a JSON object")

    cell_name = raw.get("cell_name")
    if cell_name is not None and (not isinstance(cell_name, str) or not cell_name):
        raise LayoutPlanUsageError(
            "request.options.cell_name must be a non-empty string when given"
        )
    output = raw.get("output")
    if output is not None and (not isinstance(output, str) or not output):
        raise LayoutPlanUsageError(
            "request.options.output must be a non-empty string when given"
        )

    # ``compact`` (issue #11307) opts into reroute-and-verify compaction at
    # execution; echoed only when declared, so a plan that omits it keeps its
    # normalized form unchanged.
    compact = raw.get("compact")
    if compact is not None and not isinstance(compact, bool):
        raise LayoutPlanUsageError(
            "request.options.compact must be a boolean when given"
        )

    return {
        "cell_name": cell_name,
        "output": output,
        **({"compact": compact} if compact is not None else {}),
    }


def ingest_netlist(netlist_spec: dict[str, Any], resolved_path: str) -> dict[str, Any]:
    """Build the netlist digest; an ingest failure is a ``LayoutPlanError``.

    The shared reader's hints name ``klt lvs``'s ``reference.form``/
    ``reference.deck`` keys; a layout-plan author spells the same options
    ``netlist.*``, so the message is rewritten to match (#5135).
    """
    from .layout_plan import LayoutPlanError
    from .lvs import LvsError
    from .netlist_digest import build_netlist_digest

    try:
        return build_netlist_digest(
            resolved_path,
            top=netlist_spec["top"],
            form=netlist_spec["form"],
            deck=netlist_spec["deck"],
            device_map=netlist_spec["device_map"],
            # Each MOS device's model flavour (hvi/lvt/nvt) rides along so
            # `execute` can derive `voltage_flavor` from it (#8614).
            model_flavours=True,
        )
    except LvsError as exc:
        detail = str(exc).replace("reference.form", "netlist.form")
        detail = detail.replace("reference.deck", "netlist.deck")
        raise LayoutPlanError(
            f"request.netlist could not be ingested: {detail}"
        ) from exc

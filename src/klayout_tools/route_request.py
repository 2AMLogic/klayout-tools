"""Request parsing and the error type for ``klt route`` (#5205).

See :mod:`klayout_tools.route_labelled` for the verb's design and
``docs/cli/route.md`` for the request/report contract.
"""

from __future__ import annotations

from typing import Any

from ._c_stdout import magic_output_problem, require_distinct_output
from ._jsonnum import is_finite_number
from ._paths import resolve_relative
from ._request_fields import check_known_fields
from .gen_compose_base import GenComposeError
from .gen_compose_port_access import parse_layer_pair

#: Top-level request fields (``schema`` is accepted by ``check_known_fields``).
_KNOWN_FIELDS = ("layout", "pdk", "routing", "nets", "options")

_OVERLAP_CHECKS = ("report",)

#: ``klt route`` writes the routed layout to a new file (issue #10962); an
#: output that names the input is refused before the layout is read.
_OUTPUT_NAMES_INPUT = (
    "request.options.output must differ from request.layout.gds_path: klt route "
    "writes a copy, it never edits the input in place"
)

_LABEL_KEYS = ("label", "layers", "access")
_POSITION_KEYS = ("x_um", "y_um", "layer")
_PIN_KEYS = ("cell",) + _LABEL_KEYS + ("direction_deg",) + _POSITION_KEYS


class RouteError(Exception):
    """A ``klt route`` request that cannot be fulfilled (exit code 1).

    ``code`` / ``details`` are the optional machine-readable classification
    emitted as ``error.code`` and extra ``error`` fields in the JSON envelope.
    """

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


def _require_object(raw: Any, where: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RouteError(f"{where} must be a JSON object")
    return raw


def _require_str(raw: dict[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise RouteError(f"{where}.{key} is required (a non-empty string)")
    return value


def _check_keys(raw: dict[str, Any], known: tuple[str, ...], where: str) -> None:
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise RouteError(
            f"{where} has unknown field(s): {', '.join(unknown)} -- "
            f"known: {', '.join(known)}"
        )


# --- request parsing ----------------------------------------------------------


def _parse_direction(pin: dict[str, Any], where: str) -> int | None:
    direction = pin.get("direction_deg")
    if direction is not None and (
        not is_finite_number(direction)
        or float(direction) not in (0.0, 90.0, 180.0, 270.0)
    ):
        raise RouteError(f"{where}.direction_deg must be one of 0, 90, 180, 270")
    return None if direction is None else int(direction)


def _parse_label_pin(pin: dict[str, Any], cell: str, where: str) -> dict[str, Any]:
    from .gen_compose_port_access import parse_ports_from_labels

    label = _require_str(pin, "label", where)
    name: Any = label
    if pin.get("access") is not None:
        name = {"name": label, "access": pin["access"]}
    try:
        spec = parse_ports_from_labels(
            {"layers": pin.get("layers"), "names": [name]}, where
        )
    except GenComposeError as exc:
        raise RouteError(str(exc)) from exc
    assert spec is not None
    return {
        "cell": cell,
        "label": label,
        "spec": spec,
        "direction_deg": _parse_direction(pin, where),
        "port_key": label,
    }


def _parse_position_pin(pin: dict[str, Any], cell: str, where: str) -> dict[str, Any]:
    for key in ("x_um", "y_um"):
        if not is_finite_number(pin.get(key)):
            raise RouteError(
                f"{where}.{key} is required (a finite number, um in the cell's "
                "own frame)"
            )
    layer = pin.get("layer")
    if layer is not None:
        try:
            layer = parse_layer_pair(layer, f"{where}.layer")
        except GenComposeError as exc:
            raise RouteError(str(exc)) from exc
    x_um, y_um = float(pin["x_um"]), float(pin["y_um"])
    return {
        "cell": cell,
        "x_um": x_um,
        "y_um": y_um,
        "layer": layer,
        "direction_deg": _parse_direction(pin, where),
        "port_key": f"({x_um!r}, {y_um!r})",
    }


def _parse_pin(raw: Any, where: str) -> dict[str, Any]:
    """One ``pins[]`` entry (#8241): either a *label pin* (``label`` with the
    ``ports_from_labels`` ``layers``/``access``) or a *position pin*
    (``x_um``/``y_um`` in the named cell's own frame, on an optional deck
    metal ``layer``) -- never a mix. Both name a ``cell`` and may carry
    ``direction_deg``, and both get a ``port_key``: the label text, or the
    position, which is the pin's name on its block."""
    pin = _require_object(raw, where)
    _check_keys(pin, _PIN_KEYS, where)
    cell = _require_str(pin, "cell", where)
    label_keys = [key for key in _LABEL_KEYS if pin.get(key) is not None]
    position_keys = [key for key in _POSITION_KEYS if pin.get(key) is not None]
    if label_keys and position_keys:
        raise RouteError(
            f"{where} mixes label field(s) {', '.join(label_keys)} with position "
            f"field(s) {', '.join(position_keys)} -- a pin is either a label "
            f"({', '.join(_LABEL_KEYS)}) or a position ({', '.join(_POSITION_KEYS)})"
        )
    if position_keys:
        return _parse_position_pin(pin, cell, where)
    return _parse_label_pin(pin, cell, where)


def _disambiguate_port_keys(nets: list[dict[str, Any]]) -> None:
    """Keep every position pin's port name clear of every label pin's: a
    label spelled exactly like a position key pushes that key off it."""
    labels = {pin["port_key"] for net in nets for pin in net["pins"] if "label" in pin}
    for net in nets:
        for pin in net["pins"]:
            if "label" in pin:
                continue
            key = pin["port_key"]
            while key in labels:
                key = f"@{key}"
            pin["port_key"] = key


def _check_output(gds_path: str, output: str) -> None:
    """Refuse the resolved ``options.output``: first a name that selects
    KLayout's Magic writer (issue #10753), as `klt cut` and `klt fill` refuse
    it (#10748), then a name that denotes the input layout (issue #10962)."""
    if problem := magic_output_problem(output):
        raise RouteError(problem)
    require_distinct_output(gds_path, output, RouteError, _OUTPUT_NAMES_INPUT)


def parse_request(request: Any, request_dir: str) -> dict[str, Any]:
    """Validate one ``klt route`` request and return its parsed form, with
    every path resolved against ``request_dir``.

    ``options.output``, when given, is resolved and then refused twice over,
    before the layout is read (:func:`_check_output`): a name that selects
    KLayout's Magic writer (issue #10753), then a name that denotes
    ``layout.gds_path`` (issue #10962). Each raises :class:`RouteError`; a dry
    run names no output to refuse.
    """
    request = _require_object(request, "request")
    check_known_fields(request, _KNOWN_FIELDS, verb="route", error_cls=RouteError)

    layout = _require_object(request.get("layout"), "request.layout")
    _check_keys(layout, ("gds_path", "top_cell"), "request.layout")
    gds_path = resolve_relative(
        _require_str(layout, "gds_path", "request.layout"), request_dir
    )
    top_cell = layout.get("top_cell")
    if top_cell is not None and (not isinstance(top_cell, str) or not top_cell):
        raise RouteError("request.layout.top_cell must be a non-empty string")

    pdk = _require_object(request.get("pdk"), "request.pdk")
    variant = _require_str(pdk, "variant", "request.pdk")

    routing = _require_object(request.get("routing"), "request.routing")
    _check_keys(routing, ("layer_role", "width_um"), "request.routing")
    layer_role = _require_str(routing, "layer_role", "request.routing")
    width_um = routing.get("width_um")
    if not is_finite_number(width_um) or float(width_um) <= 0:
        raise RouteError("request.routing.width_um is required (a number > 0)")

    raw_nets = request.get("nets")
    if not isinstance(raw_nets, list):
        raise RouteError("request.nets must be an array")
    nets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw_net in enumerate(raw_nets):
        where = f"request.nets[{index}]"
        net = _require_object(raw_net, where)
        _check_keys(net, ("net", "pins"), where)
        name = _require_str(net, "net", where)
        if name in seen:
            raise RouteError(f"request.nets contains duplicate net '{name}'")
        seen.add(name)
        raw_pins = net.get("pins")
        if not isinstance(raw_pins, list) or len(raw_pins) < 2:
            raise RouteError(f"{where}.pins must have at least two pins")
        nets.append(
            {
                "net": name,
                "pins": [
                    _parse_pin(pin, f"{where}.pins[{i}]")
                    for i, pin in enumerate(raw_pins)
                ],
            }
        )
    _disambiguate_port_keys(nets)

    options = _require_object(request.get("options", {}), "request.options")
    _check_keys(options, ("overlap_check", "output"), "request.options")
    overlap_check = options.get("overlap_check", "report")
    if overlap_check not in _OVERLAP_CHECKS:
        raise RouteError(
            f"request.options.overlap_check '{overlap_check}' is not supported "
            f"-- allowed: {', '.join(_OVERLAP_CHECKS)}"
        )
    output = options.get("output")
    if output is not None and (not isinstance(output, str) or not output):
        raise RouteError("request.options.output must be a non-empty string")
    output = None if output is None else resolve_relative(output, request_dir)
    if output is not None:
        _check_output(gds_path, output)

    return {
        "gds_path": gds_path,
        "top_cell": top_cell,
        "variant": variant,
        "layer_role": layer_role,
        "width_um": float(width_um),
        "nets": nets,
        "output": output,
    }

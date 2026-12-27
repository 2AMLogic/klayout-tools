"""Socket-descriptor validation: the pure-JSON half of ``klt socket-check``.

Split out of :mod:`klayout_tools.socket_check` (issue #8584) so that module
keeps only the layout checks and their orchestration. Everything here takes
already-decoded JSON and returns a normalised descriptor dict (or raises
:class:`SocketCheckError`); it never opens a file and needs neither
``klayout.db`` nor :mod:`klayout_tools._paths`. ``socket_check`` re-exports
the public names (:class:`SocketCheckError`, :data:`SOCKET_SCHEMA`,
:data:`POWER_PORT_EDGES`), so every existing
``from klayout_tools.socket_check import ...`` keeps working.

Validation is by hand against the shape in
``docs/schemas/socket.schema.json`` (mirroring ``draw.py``/``gen.py``'s
request-validation convention, not a ``jsonschema`` runtime dependency -- the
schema file itself is validated against real descriptor fixtures in
``tests/test_socket_check.py`` instead).

Import-graph position: a leaf of the ``socket_check`` verb group, alongside
``socket_pin_match``. ``socket_power_ports`` and ``socket_check`` import it;
it imports neither.
"""

from __future__ import annotations

from typing import Any, TypeGuard

from ._jsonnum import is_finite_number, is_int

#: Descriptor format identifier (see ``docs/schemas/socket.schema.json``).
SOCKET_SCHEMA = "klt.socket/1"

#: The four outline edges, in report order (issue #2839).
POWER_PORT_EDGES: tuple[str, ...] = ("left", "bottom", "right", "top")

#: Valid ``pins[].direction``/``pins[].use`` values -- LEF's own ``PIN
#: DIRECTION``/``PIN USE`` vocabulary (LEF 5.7 section 5.6.2). Optional,
#: descriptive-only fields in this module (``klt socket-check`` never checks
#: them against drawn geometry -- there is no mechanical way to derive
#: signal direction from geometry alone); :mod:`klayout_tools.lef_abstract`
#: (issue #438) is the first consumer that reads them, to classify a LEF
#: ``PIN`` it emits without guessing when the descriptor already states it.
_VALID_PIN_DIRECTIONS = frozenset({"INPUT", "OUTPUT", "INOUT", "FEEDTHRU"})
_VALID_PIN_USES = frozenset({"SIGNAL", "ANALOG", "POWER", "GROUND", "CLOCK"})

#: Largest absolute coordinate, in database units, that ``klt socket-check``
#: accepts from a descriptor (issue #10959). KLayout's coordinates are signed
#: 32-bit integers; a pin's position is probed one database unit either side,
#: and a region boolean on a box touching either end of the range is unsafe
#: (``layout_diff_flat._BOOLEAN_COORD_MAX``), so ``2**31 - 2`` is the last
#: value that cannot raise inside ``klayout.db``.
DBU_COORDINATE_LIMIT = 2**31 - 2


class SocketCheckError(Exception):
    """Raised when a layout cannot be checked against a socket descriptor:
    bad layout file, missing/unreadable/malformed descriptor file, or a
    descriptor that fails validation against the documented shape.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback.
    """


#: Largest layer number or datatype a descriptor may name. KLayout holds
#: both as signed 32-bit integers and its ``Layout.find_layer`` raises
#: ``TypeError`` on a larger one, which escaped as a traceback rather than
#: the error envelope (issue #10966); a negative one names no stream layer.
MAX_LAYER_VALUE = 2**31 - 1


def _is_layer_pair(value: Any) -> TypeGuard[list[int]]:
    """``True`` for a ``[layer, datatype]`` pair of integers. A
    :class:`~typing.TypeGuard`, so a caller that has just passed it can index
    the pair without a cast."""
    return isinstance(value, list) and len(value) == 2 and all(is_int(v) for v in value)


def _require_layer_range(pair: list[int], what: str) -> None:
    """Refuse a ``[layer, datatype]`` pair with a component outside
    ``0..MAX_LAYER_VALUE``; ``what`` names the field, as
    :func:`_require_non_negative` does. Call it once :func:`_is_layer_pair`
    has passed, so a pair of the wrong shape keeps the message it had."""
    for position, component in enumerate(("layer number", "datatype")):
        if not 0 <= pair[position] <= MAX_LAYER_VALUE:
            raise SocketCheckError(
                f"{what} must be a [layer, datatype] pair of integers in "
                f"0..{MAX_LAYER_VALUE} (got {pair[position]} as its {component})"
            )


def _require_non_negative(value: Any, what: str) -> None:
    """Refuse a non-finite or negative number; ``None`` means omitted."""
    if value is not None and (not is_finite_number(value) or value < 0):
        raise SocketCheckError(f"{what} must be a finite, non-negative number")


# --------------------------------------------------------------------------- #
# descriptor validation
# --------------------------------------------------------------------------- #


def validate_socket_descriptor(data: Any) -> dict[str, Any]:
    """Validate an already-decoded socket descriptor and normalise it.

    Validates against the shape documented in
    ``docs/schemas/socket.schema.json`` (see this module's docstring).

    Returns a dict with every field normalised to its declared default
    (``pins``/``reserved_layers``/``budgets`` always lists, ``name`` always
    present even if ``None``).

    Raises :class:`SocketCheckError` for a non-object top level or any field
    that fails validation. Reading and JSON-decoding the file is
    :func:`klayout_tools.socket_check.load_socket_descriptor`'s job.
    """
    if not isinstance(data, dict):
        raise SocketCheckError("socket descriptor must decode to a JSON object")

    schema_id = data.get("schema")
    if schema_id is not None and schema_id != SOCKET_SCHEMA:
        raise SocketCheckError(
            f"socket descriptor 'schema' must be {SOCKET_SCHEMA!r} if present, "
            f"got {schema_id!r}"
        )

    outline = _validate_outline(data.get("outline"))
    pins = _validate_pins(data.get("pins") or [])
    reserved_layers = _validate_reserved_layers(data.get("reserved_layers") or [])
    budgets = _validate_budgets(data.get("budgets") or [])

    power_ports = _validate_power_ports(data.get("power_ports"))

    name = data.get("name")
    if name is not None and not isinstance(name, str):
        raise SocketCheckError("socket descriptor 'name' must be a string or null")

    return {
        "name": name,
        "outline": outline,
        "pins": pins,
        "reserved_layers": reserved_layers,
        "budgets": budgets,
        "power_ports": power_ports,
    }


def validate_socket_descriptor_range(descriptor: dict[str, Any], dbu_um: float) -> None:
    """Refuse a validated descriptor's micrometre value the layout's database
    unit ``dbu_um`` cannot hold, naming the field (issue #10959).

    :func:`validate_socket_descriptor` knows no database unit and accepts any
    finite number. The checks round ``outline.x0/y0/x1/y1``, ``pins[].x``/
    ``y`` and ``pins[].tolerance_um`` to database-unit integers, and past
    KLayout's coordinate range that raises inside ``klayout.db`` (a supply
    pin's probe box, a ``power_ports`` corridor to an outline corner) or in
    :func:`round` once ``value / dbu_um`` is itself infinite. So
    ``run_socket_check`` calls this once the layout is loaded, before any
    check converts: every value must satisfy ``abs(value / dbu_um) <=
    DBU_COORDINATE_LIMIT + 0.5``, the bound :func:`round` keeps within
    ``+-DBU_COORDINATE_LIMIT``, whatever the pin's ``use``.

    Raises :class:`SocketCheckError` for the first value past it.
    """
    limit_um = DBU_COORDINATE_LIMIT * dbu_um
    fields = [
        (f"outline.{key}", descriptor["outline"][key])
        for key in ("x0", "y0", "x1", "y1")
    ]
    for index, pin in enumerate(descriptor["pins"]):
        fields.extend(
            (f"pins[{index}].{key}", pin[key]) for key in ("x", "y", "tolerance_um")
        )
    for field, value in fields:
        if abs(value / dbu_um) > DBU_COORDINATE_LIMIT + 0.5:
            raise SocketCheckError(
                f"socket descriptor '{field}' must lie within "
                f"{-limit_um:.12g}..{limit_um:.12g} um for this layout's "
                f"{dbu_um:g} um database unit (got {value!r})"
            )


def _validate_outline(outline: Any) -> dict[str, float]:
    if not isinstance(outline, dict):
        raise SocketCheckError(
            "socket descriptor 'outline' is required and must be an object with "
            "x0/y0/x1/y1 (micrometres)"
        )
    for key in ("x0", "y0", "x1", "y1"):
        if not is_finite_number(outline.get(key)):
            raise SocketCheckError(
                f"socket descriptor 'outline.{key}' is required and must be a "
                "finite number"
            )
    if outline["x1"] <= outline["x0"] or outline["y1"] <= outline["y0"]:
        raise SocketCheckError(
            "socket descriptor 'outline' must satisfy x1 > x0 and y1 > y0"
        )
    return {
        "x0": float(outline["x0"]),
        "y0": float(outline["y0"]),
        "x1": float(outline["x1"]),
        "y1": float(outline["y1"]),
    }


def _validate_pins(pins: Any) -> list[dict[str, Any]]:
    if not isinstance(pins, list):
        raise SocketCheckError("socket descriptor 'pins' must be a list")
    validated = [_validate_pin(pin, i) for i, pin in enumerate(pins)]
    # A conductor_only entry is never looked up as a label, so another entry
    # of the same published name must carry the label check (issue #10916).
    labelled = {pin["name"] for pin in validated if not pin["conductor_only"]}
    for index, pin in enumerate(validated):
        if pin["conductor_only"] and pin["name"] not in labelled:
            raise SocketCheckError(
                f"socket descriptor 'pins[{index}].conductor_only' needs "
                f"another entry named '{pin['name']}' without it: every "
                "published pin keeps one label check"
            )
    return validated


def _is_pin_enum(value: Any, choices: frozenset[str]) -> bool:
    """Only strings can name an enum member in a JSON descriptor."""
    return isinstance(value, str) and value in choices


def _validate_pin(pin: Any, index: int) -> dict[str, Any]:
    """Validate one ``pins[index]`` entry and normalise it. Checks run in the
    descriptor's field order, so a pin with several faults always reports the
    same one first."""
    if not isinstance(pin, dict):
        raise SocketCheckError(f"socket descriptor 'pins[{index}]' must be an object")
    name = pin.get("name")
    if not isinstance(name, str) or not name:
        raise SocketCheckError(
            f"socket descriptor 'pins[{index}].name' is required and must be a "
            "non-empty string"
        )
    label = _validate_label(pin.get("label"), index)
    what = f"socket descriptor 'pins[{index}].layer'"
    layer = pin.get("layer")
    if not _is_layer_pair(layer):
        raise SocketCheckError(f"{what} must be a [layer, datatype] pair of integers")
    _require_layer_range(layer, what)
    _validate_pin_coords(pin, index)
    tolerance_um = pin.get("tolerance_um")

    direction = pin.get("direction")
    if direction is not None and not _is_pin_enum(direction, _VALID_PIN_DIRECTIONS):
        raise SocketCheckError(
            f"socket descriptor 'pins[{index}].direction' must be one of: "
            + ", ".join(sorted(_VALID_PIN_DIRECTIONS))
        )
    use = pin.get("use")
    if use is not None and not _is_pin_enum(use, _VALID_PIN_USES):
        raise SocketCheckError(
            f"socket descriptor 'pins[{index}].use' must be one of: "
            + ", ".join(sorted(_VALID_PIN_USES))
        )
    metal_layer = _validate_metal_layer(pin.get("metal_layer"), index)

    normalised = {
        "name": name,
        "label": label,
        "layer": (layer[0], layer[1]),
        "x": float(pin["x"]),
        "y": float(pin["y"]),
        "tolerance_um": float(tolerance_um) if tolerance_um is not None else 0.0,
        "width_um": pin.get("width_um"),
        "height_um": pin.get("height_um"),
        "direction": direction,
        "use": use,
        "metal_layer": metal_layer,
    }
    # Last in field order: its refusals read the fields validated above it.
    normalised["conductor_only"] = _validate_conductor_only(
        pin.get("conductor_only"), normalised, index
    )
    return normalised


def _validate_conductor_only(value: Any, pin: dict[str, Any], index: int) -> bool:
    """A pin's optional ``conductor_only`` (issue #10916): ``true`` marks an
    entry that stands for drawn conductor and has no label at its position,
    so ``klt lef-abstract`` can give its ``PIN`` a further ``PORT``. Such an
    entry is graded against the conductor under its exact point, which is
    why a ``label`` or a ``tolerance_um`` contradicts it, and so does a
    ``metal_layer`` on another GDS layer: ``lef-abstract`` never reads
    ``metal_layer`` and would not find that conductor. ``pin`` is the entry
    as :func:`_validate_pin` has already normalised it."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise SocketCheckError(
            f"socket descriptor 'pins[{index}].conductor_only' must be a "
            "boolean or null"
        )
    if not value:
        return False
    what = f"socket descriptor 'pins[{index}].conductor_only'"
    if pin["label"] is not None:
        raise SocketCheckError(f"{what} cannot be combined with a 'label'")
    if pin["tolerance_um"] != 0:
        raise SocketCheckError(
            f"{what} cannot be combined with a non-zero 'tolerance_um': klt "
            "lef-abstract matches the exact point"
        )
    metal_layer = pin["metal_layer"]
    if metal_layer is not None and metal_layer[0] != pin["layer"][0]:
        raise SocketCheckError(
            f"{what} cannot be combined with a 'metal_layer' on another GDS "
            "layer: klt lef-abstract searches from 'layer' and would not find "
            "that conductor"
        )
    return True


def _validate_pin_coords(pin: dict[str, Any], index: int) -> None:
    """Check one pin's numeric position (``x``, ``y``, ``tolerance_um``) and
    descriptive size (``width_um``, ``height_um``) fields, raising on the
    first fault. Validation only: ``_validate_pin`` converts the values when
    it builds the normalised pin, after every other field has passed, so a
    pin with several faults reports the same one it always did."""
    for key in ("x", "y"):
        if not is_finite_number(pin.get(key)):
            raise SocketCheckError(
                f"socket descriptor 'pins[{index}].{key}' is required and must be "
                "a finite number"
            )
    _require_non_negative(
        pin.get("tolerance_um"), f"socket descriptor 'pins[{index}].tolerance_um'"
    )
    for key in ("width_um", "height_um"):
        value = pin.get(key)
        if value is not None and not is_finite_number(value):
            raise SocketCheckError(
                f"socket descriptor 'pins[{index}].{key}' must be a finite number"
            )


def _validate_label(label: Any, index: int) -> str | None:
    """A pin's optional ``label`` (issue #8370) -- the physical text drawn
    in the layout, looked up in place of ``name`` -- or ``None`` when
    absent."""
    if label is None:
        return None
    if not isinstance(label, str) or not label:
        raise SocketCheckError(
            f"socket descriptor 'pins[{index}].label' must be a non-empty "
            "string or null"
        )
    return label


def _validate_metal_layer(metal_layer: Any, index: int) -> tuple[int, int] | None:
    """A pin's optional ``metal_layer`` (issue #2839), as a tuple."""
    if metal_layer is None:
        return None
    if not _is_layer_pair(metal_layer):
        raise SocketCheckError(
            f"socket descriptor 'pins[{index}].metal_layer' must be a "
            "[layer, datatype] pair of integers or null"
        )
    _require_layer_range(metal_layer, f"socket descriptor 'pins[{index}].metal_layer'")
    return (metal_layer[0], metal_layer[1])


def _validate_power_ports(power_ports: Any) -> dict[str, Any] | None:
    """Validate the descriptor's optional ``power_ports`` object (issue
    #2839). ``None`` when absent -- the ``power_ports`` check then stays
    skipped unless the caller requests it."""
    if power_ports is None:
        return None
    if not isinstance(power_ports, dict):
        raise SocketCheckError("socket descriptor 'power_ports' must be an object")
    unknown = set(power_ports) - {"edge_band_um", "edges", "allowed_layers"}
    if unknown:
        raise SocketCheckError(
            "socket descriptor 'power_ports' has unknown field(s): "
            + ", ".join(sorted(unknown))
        )
    band = power_ports.get("edge_band_um")
    _require_non_negative(band, "socket descriptor 'power_ports.edge_band_um'")
    edges = power_ports.get("edges")
    if edges is not None and (
        not isinstance(edges, list)
        or not edges
        or any(edge not in POWER_PORT_EDGES for edge in edges)
    ):
        raise SocketCheckError(
            "socket descriptor 'power_ports.edges' must be a non-empty list of: "
            + ", ".join(POWER_PORT_EDGES)
        )
    allowed = power_ports.get("allowed_layers")
    if allowed is not None and (
        not isinstance(allowed, list) or not all(_is_layer_pair(v) for v in allowed)
    ):
        raise SocketCheckError(
            "socket descriptor 'power_ports.allowed_layers' must be a list of "
            "[layer, datatype] pairs of integers or null"
        )
    if allowed is not None:
        for i, pair in enumerate(allowed):
            _require_layer_range(
                pair, f"socket descriptor 'power_ports.allowed_layers[{i}]'"
            )
    return {
        "edge_band_um": float(band) if band is not None else None,
        "edges": list(edges) if edges is not None else None,
        "allowed_layers": (
            [(v[0], v[1]) for v in allowed] if allowed is not None else None
        ),
    }


def _validate_reserved_layers(reserved_layers: Any) -> list[tuple[int, int]]:
    if not isinstance(reserved_layers, list):
        raise SocketCheckError("socket descriptor 'reserved_layers' must be a list")

    validated: list[tuple[int, int]] = []
    for i, entry in enumerate(reserved_layers):
        if not _is_layer_pair(entry):
            raise SocketCheckError(
                f"socket descriptor 'reserved_layers[{i}]' must be a "
                "[layer, datatype] pair of integers"
            )
        _require_layer_range(entry, f"socket descriptor 'reserved_layers[{i}]'")
        validated.append((entry[0], entry[1]))
    return validated


def _validate_budgets(budgets: Any) -> list[dict[str, Any]]:
    if not isinstance(budgets, list):
        raise SocketCheckError("socket descriptor 'budgets' must be a list")

    validated: list[dict[str, Any]] = []
    for i, budget in enumerate(budgets):
        if not isinstance(budget, dict):
            raise SocketCheckError(
                f"socket descriptor 'budgets[{i}]' must be an object"
            )
        name = budget.get("name")
        if not isinstance(name, str) or not name:
            raise SocketCheckError(
                f"socket descriptor 'budgets[{i}].name' is required and must be "
                "a non-empty string"
            )
        if not is_finite_number(budget.get("value")):
            raise SocketCheckError(
                f"socket descriptor 'budgets[{i}].value' is required and must "
                "be a finite number"
            )
        unit = budget.get("unit")
        if not isinstance(unit, str) or not unit:
            raise SocketCheckError(
                f"socket descriptor 'budgets[{i}].unit' is required and must be "
                "a non-empty string"
            )
        notes = budget.get("notes")
        if notes is not None and not isinstance(notes, str):
            raise SocketCheckError(
                f"socket descriptor 'budgets[{i}].notes' must be a string or null"
            )
        validated.append(
            {
                "name": name,
                "value": float(budget["value"]),
                "unit": unit,
                "notes": notes,
            }
        )
    return validated


def _budgets_report(budgets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": budget["name"],
            "value": budget["value"],
            "unit": budget["unit"],
            "notes": budget["notes"],
            "status": "declared_unverified",
        }
        for budget in budgets
    ]

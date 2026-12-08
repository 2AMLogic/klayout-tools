"""A vendor PCell's parameter declarations, described and request-checked.

The two halves of how ``klt gen --pdk-pcell`` deals with a loaded vendor
declaration's parameters, moved here from
:mod:`klayout_tools.pdk_pcell` (file-size ratchet, as
:mod:`klayout_tools.pdk_pcell_variant` and
:mod:`klayout_tools.pdk_pcell_checks` were before it) when issue #9390
added choice parameters:

* **described** -- the ``params[]`` entries ``klt gen --list-pdk-pcells``
  reports per cell (:func:`describe_params`);
* **request-checked** -- each ``--params`` value type-checked against the
  vendor's own declaration (:func:`resolve_pcell_params`) before
  ``Layout.add_pcell_variant`` sees it.

A ``TypeList`` parameter is two different things depending on whether the
vendor lists choices on it (:data:`TYPE_LIST`), and KLayout forwards both to
the vendor's ``produce_impl`` unchecked -- no coercion, no membership check:

* with no choices it is an ordinary list, a JSON array in a request;
* with choices it is a **choice parameter**: the vendor compares it against
  one of the choice values (gf180mcu's ``nfet``/``pfet``:
  ``if self.volt == "6V"``), so only the choice value *itself* selects a
  choice. Before issue #9390 an array was the only spelling accepted here
  for any ``TypeList``; for a choice parameter it reached the vendor as a
  list, matched none of its comparisons, and silently drew the
  default-choice device.

This module imports :class:`~klayout_tools.pdk_pcell.PdkPCellError` at call
time, not import time, because that module imports this one -- the same
shape :mod:`klayout_tools.pdk_pcell_checks` has.
"""

from __future__ import annotations

from typing import Any

from .gen import PARAM_TYPE_NAMES, GenError, coerce_param

#: PCell parameter types a request value is accepted for. KLayout also
#: declares ``TypeShape`` (5), ``TypeCallback`` (7) and ``TypeNone`` (8),
#: none of which have a meaningful JSON spelling -- a vendor PCell that
#: declares one can still be instantiated, that parameter just cannot be
#: overridden from ``--params`` (it keeps the vendor's own default).
SETTABLE_PARAM_TYPES = frozenset({0, 1, 2, 3, 4, 6})

#: ``TypeLayer``. Held as its own constant because it is the one settable type
#: :func:`klayout_tools.gen.coerce_param` does not handle (no built-in
#: generator exposes a request-facing layer parameter -- all hidden, #6757).
TYPE_LAYER = 4

TYPE_LIST = 6


def describe_params(declaration: Any) -> list[dict[str, Any]]:
    """The ``params[]`` entries ``--list-pdk-pcells`` reports for one cell."""
    if declaration is None:  # pragma: no cover - defensive
        return []
    return [
        {
            "name": param.name,
            "type": PARAM_TYPE_NAMES.get(param.type, type_name(param.type)),
            "default": jsonable(param.default),
            "description": param.description,
            "hidden": bool(param.hidden),
            "settable": param.type in SETTABLE_PARAM_TYPES,
            "choices": [jsonable(choice) for choice in choice_values(param)],
        }
        for param in declaration.get_parameters()
    ]


def type_name(ptype: int) -> str:
    """Name the PCell parameter types no built-in generator uses.

    ``PARAM_TYPE_NAMES`` in :mod:`klayout_tools.gen` only covers the types
    klt's own generators declare; a vendor PCell may declare a layer, shape,
    or callback parameter too, and reporting ``"unknown"`` for a perfectly
    well-known ``TypeLayer`` would be misleading.
    """
    return {TYPE_LAYER: "layer", 5: "shape", 7: "callback", 8: "none"}.get(
        ptype, "unknown"
    )


def jsonable(value: Any) -> Any:
    """Coerce a PCell parameter default into something ``json.dumps`` accepts.

    JSON primitives pass through untouched; a ``pya`` value (e.g. a
    ``LayerInfo`` default on a ``TypeLayer`` parameter) is rendered with its
    own ``str()``, which for ``LayerInfo`` is the canonical ``"<layer>/
    <datatype>"`` spelling this module also *accepts* as a request value.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    return str(value)


def resolve_pcell_params(
    library: str,
    pcell_name: str,
    declaration: Any,
    raw_params: dict[str, Any],
) -> dict[str, Any]:
    """Type-check ``raw_params`` against the vendor declaration's own schema.

    Only the parameters the request names are returned -- every other one keeps
    the *vendor's* default, resolved by KLayout itself inside
    ``add_pcell_variant``. klt never restates a vendor default.

    Raises :class:`~klayout_tools.pdk_pcell.PdkPCellError` for an unknown
    parameter name and for a value its parameter cannot take: a choice
    parameter accepts only one of its choices (:func:`coerce_choice_param`),
    a ``TypeLayer`` takes :func:`coerce_layer_param`'s spellings, and every
    other settable type follows :func:`klayout_tools.gen.coerce_param`.
    """
    from .pdk_pcell import PdkPCellError

    ref = f"{library}/{pcell_name}"
    declared = {param.name: param for param in declaration.get_parameters()}

    unknown = sorted(set(raw_params) - set(declared))
    if unknown:
        raise PdkPCellError(
            f"PDK PCell '{ref}': unknown params: {', '.join(unknown)} "
            "(see `klt gen --list-pdk-pcells`)"
        )

    values: dict[str, Any] = {}
    for name, value in raw_params.items():
        param = declared[name]
        if param.type == TYPE_LAYER:
            values[name] = coerce_layer_param(ref, name, value)
        elif param.type == TYPE_LIST and (choices := choice_values(param)):
            values[name] = coerce_choice_param(ref, name, value, choices)
        elif param.type in SETTABLE_PARAM_TYPES:
            try:
                values[name] = coerce_param(ref, name, value, param.type)
            except GenError as exc:
                raise PdkPCellError(str(exc)) from exc
        else:
            raise PdkPCellError(
                f"PDK PCell '{ref}': params.{name} has PCell parameter type "
                f"'{type_name(param.type)}', which has no JSON spelling -- "
                "it cannot be set from --params (the vendor's default is used)"
            )
    return values


def choice_values(param: Any) -> list[Any]:
    """The values a vendor declaration's choices stand for, empty when it
    declares none (KLayout's ``choice_values()``).

    These, not ``choice_descriptions()``, are what KLayout hands
    ``produce_impl`` for the selected choice: ``add_choice(description,
    value)`` files its *second* argument here, and a vendor's own
    ``add_choice("6V", "6V")`` is the string its ``produce_impl`` compares
    against.
    """
    return list(param.choice_values())


def coerce_choice_param(ref: str, name: str, value: Any, choices: list[Any]) -> Any:
    """Accept a request value equal to one of ``choices``, refuse the rest.

    A ``TypeList`` parameter with choices is a *choice* parameter: KLayout
    forwards whatever it is given to the vendor's ``produce_impl`` -- no
    coercion, no membership check -- and the vendor compares it against the
    choice value (gf180mcu: ``if self.volt == "6V"``). Only that value
    itself selects a choice. The array every ``TypeList`` parameter used to
    accept here reaches the vendor as a list, matches none of its
    comparisons and silently draws the default-choice device (issue #9390),
    so it is refused along with every other non-member value.

    The request is matched against each choice's **listed spelling**
    (:func:`jsonable`, the ``choices`` entry ``--list-pdk-pcells`` shows), never
    against the raw choice object with ``==``: a choice that is a ``pya`` value
    (a ``LayerInfo``) raises ``TypeError`` from its own ``__eq__`` when compared
    with a string, which would turn a request for *another* choice into a
    traceback. The match returns the **declared** choice, not the caller's
    value, so the vendor receives exactly the type it declared -- a request of
    ``5.0`` for the declared integer ``5`` hands the vendor ``5``, and a
    ``LayerInfo`` choice requested by its ``"9/1"`` spelling arrives as the
    ``LayerInfo``. (Two choices that list the same spelling cannot be told apart
    by a JSON request; the first declared wins.)
    """
    from .pdk_pcell import PdkPCellError

    for choice in choices:
        if json_equal(value, jsonable(choice)):
            return choice
    listed = ", ".join(repr(jsonable(choice)) for choice in choices)
    raise PdkPCellError(
        f"PDK PCell '{ref}': params.{name} is a choice parameter: pass one of "
        f"{listed} (the choice value itself, not an array; "
        "see `klt gen --list-pdk-pcells`)"
    )


def json_equal(left: Any, right: Any) -> bool:
    """Whether two JSON values are the same value, at every depth.

    Python's ``==`` equates ``True`` with ``1`` and ``1.0`` with ``1``; a
    vendor that branches on a choice does not (``True`` is not the integer
    choice ``1``), so the comparison keeps a ``bool`` apart from a number at
    every nesting level -- ``[true]`` is not ``[1]``. Numbers compare by value
    (``5.0`` is the choice ``5``; the caller maps a match back to the declared
    value, so the vendor never sees the float). Only JSON values are compared,
    so a non-JSON operand is simply unequal rather than an error.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(
            json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            json_equal(left[key], right[key]) for key in left
        )
    if left is None or right is None:
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return isinstance(left, str) and isinstance(right, str) and left == right


def coerce_layer_param(ref: str, name: str, value: Any) -> Any:
    """Coerce a request value for a ``TypeLayer`` parameter into a ``LayerInfo``.

    Accepts KLayout's own ``"<layer>/<datatype>"`` spelling (the same one
    ``LayerInfo.to_s()`` emits, so a ``--list-pdk-pcells`` default round-trips
    verbatim), a layer *name* string, or an explicit
    ``{"layer": int, "datatype": int}`` object.
    """
    import klayout.db as kdb

    from .pdk_pcell import PdkPCellError

    if isinstance(value, str):
        try:
            return kdb.LayerInfo.from_string(value)
        except Exception as exc:  # - reported as a param error
            raise PdkPCellError(
                f"PDK PCell '{ref}': params.{name} is not a valid layer "
                f"specification: {value!r}"
            ) from exc
    if isinstance(value, dict):
        layer = value.get("layer")
        datatype = value.get("datatype", 0)
        if isinstance(layer, int) and isinstance(datatype, int):
            return kdb.LayerInfo(layer, datatype)
    raise PdkPCellError(
        f"PDK PCell '{ref}': params.{name} must be a layer string "
        '(e.g. \'67/20\') or a {"layer": int, "datatype": int} object'
    )

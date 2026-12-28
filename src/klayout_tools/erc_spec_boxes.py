"""Micrometre-box parsers and small tie-key validators for ``ties[]`` /
``nets[]`` spec entries (split out of ``erc_spec.py`` to keep that file
under its size ceiling, issues #5343, #9067 and #9357), and
:func:`grid_box`, the one place ERC turns a validated box into grid
coordinates (issue #9829), and :func:`_expected_conductor_region`, a role's
expected footprint as one grid region.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number


def _parse_um_box(
    value: Any, field: str, spec_path: str, *carried: str
) -> tuple[float, float, float, float]:
    """One ``[left, bottom, right, top]`` micrometre box at ``field`` -- the
    validation every literal-geometry key shares: :func:`_parse_um_boxes`
    applies it to each box of a list, and ``ties[].anchor.box`` (issue
    #9067, :func:`_parse_anchor`) to the single box it takes.

    ``[left, bottom, right, top]`` is the same tuple
    :func:`~klayout_tools._layout.clip_box` already converts for ``klt
    clip``/``components.py``. Validated rather than coerced: a 3-element
    array, a non-number, a bool (JSON ``true`` is not a coordinate), a
    non-finite number (``NaN`` / ``Infinity``, which ``json`` accepts bare,
    or an integer too large for a ``float``, issue #9086), or an
    inverted/degenerate extent is a spec error, since a silently-dropped box
    would weaken an assertion the caller believes they made.

    ``carried`` is what ``field`` holds that the spec wrote -- a
    ``stackup`` name under ``expected_conductor_boxes`` (issue #10818) --
    for the error to hand up to the text error line.
    """
    from .erc_spec import ErcError  # deferred: erc_spec imports this module

    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(is_finite_number(v) for v in value)
    ):
        raise ErcError(
            f"spec '{spec_path}': {field} must be a 4-number "
            "[left, bottom, right, top] array of finite numbers",
            *carried,
        )
    left, bottom, right, top = (float(v) for v in value)
    if left >= right or bottom >= top:
        raise ErcError(
            f"spec '{spec_path}': {field} must have left < right and bottom < top",
            *carried,
        )
    return left, bottom, right, top


def _parse_um_boxes(
    entry: dict[str, Any],
    key: str,
    spec_path: str,
    index: int,
    section: str = "ties",
) -> list[tuple[float, float, float, float]]:
    """One spec entry's ``[left, bottom, right, top]`` micrometre box list
    under ``key`` -- the shared parser behind ``ties[].tap_boxes`` (issue
    #2234, :func:`_parse_tap_boxes`), ``ties[].well_boxes`` (issue #2255,
    :func:`_parse_well_boxes`), ``ties[].well_requires_boxes`` /
    ``ties[].well_excludes_boxes`` (issue #2540, :func:`_parse_well_selection`)
    and ``nets[].unlabelled_allowed_boxes`` (issue #2524,
    :func:`_parse_unlabelled_allowed_boxes`), which take the identical
    literal-geometry shape and differ only in what the boxes *mean*.

    Omitted/``null`` -> ``[]``. Each box goes through :func:`_parse_um_box`.

    ``section`` names the spec array the entry came from, so the error
    message points at the caller's own key path (``ties[2].tap_boxes[0]`` vs.
    ``nets[1].unlabelled_allowed_boxes[0]``) rather than at whichever array
    happened to be the first user of this parser.
    """
    from .erc_spec import ErcError  # deferred: erc_spec imports this module

    raw = entry.get(key, [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ErcError(
            f"spec '{spec_path}': {section}[{index}].{key} must be an array of "
            "[left, bottom, right, top] micrometre boxes"
        )
    return [
        _parse_um_box(value, f"{section}[{index}].{key}[{j}]", spec_path)
        for j, value in enumerate(raw)
    ]


def _parse_expected_conductor_boxes(
    entry: dict[str, Any], spec_path: str, index: int, stackup_names: list[str]
) -> dict[str, list[tuple[float, float, float, float]]]:
    """Validate each role's expected footprint in selected-top coordinates.

    An error whose message shows a ``stackup`` name as the spec wrote it
    carries the name, for the text error line to escape (issue #10818). The
    unknown-role error shows it through ``repr()``, which escapes itself.
    """
    from .erc_spec import ErcError

    key = "expected_conductor_boxes"
    if key not in entry:
        return {}
    field = f"nets[{index}].{key}"
    raw = entry[key]
    if not isinstance(raw, dict) or not raw:
        raise ErcError(f"spec '{spec_path}': {field} must be a non-empty object")
    for conflict in (
        "roles",
        "unlabelled_allowed_boxes",
        "unlabelled_allow_device_connected",
    ):
        if conflict in entry:
            raise ErcError(f"spec '{spec_path}': {field} conflicts with {conflict}")
    result = {}
    for role, boxes in raw.items():
        if role not in stackup_names:
            raise ErcError(
                f"spec '{spec_path}': {field} names unknown stackup role {role!r}"
            )
        if not isinstance(boxes, list) or not boxes:
            raise ErcError(
                f"spec '{spec_path}': {field}.{role} must be a non-empty "
                "array of boxes",
                role,
            )
        result[role] = [
            _parse_um_box(box, f"{field}.{role}[{i}]", spec_path, role)
            for i, box in enumerate(boxes)
        ]
    return result


def _parse_tap_boxes(
    entry: dict[str, Any], spec_path: str, index: int
) -> list[tuple[float, float, float, float]]:
    """``ties[].tap_boxes`` (optional, issue #2234): a caller *assertion* of
    where the tap geometry is, as a list of ``[left, bottom, right, top]``
    micrometre boxes intersected into ``tap_layer``. Composes with
    ``tap_requires`` (both narrow the same region) but, unlike it, needs no
    PDK marker layer to exist at all: a stream whose taps are genuinely
    drawn but carry no distinguishing implant/marker layer can point
    directly at them instead. Omitted/``null`` -> ``[]`` (no assertion,
    pre-#2234 behaviour, byte-identical). Split out of :func:`_validate_ties`
    to keep that function under the repo's C901 complexity ratchet, as
    :func:`_parse_tap_requires` is.
    """
    return _parse_um_boxes(entry, "tap_boxes", spec_path, index)


def _parse_well_boxes(
    entry: dict[str, Any], spec_path: str, index: int
) -> list[tuple[float, float, float, float]]:
    """``ties[].well_boxes`` (optional, issue #2255): a caller *assertion*
    of the substrate/well region this tie is about, for a block that draws
    no well/tub layer for it to name -- the same ``[left, bottom, right,
    top]`` micrometre box list ``tap_boxes`` takes, and deliberately so, but
    a fundamentally different kind of claim.

    ``tap_boxes`` **narrows** a required, drawn ``tap_layer``: it composes
    with the geometry, and the geometry is still what is measured. This
    **substitutes** for a required drawn layer, so the region it names is
    not corroborated by anything in the stream at all. That is why it is
    valid only with ``well_layer: null`` (:func:`_parse_well_declaration`),
    why it is graded under its own coverage classification rather than
    folded into ``checked_by_assertion``, and why it carries its own
    degeneracy test (:func:`_degenerate_tie_reasons`).
    """
    return _parse_um_boxes(entry, "well_boxes", spec_path, index)


def _parse_isolation_boxes(
    entry: dict[str, Any], spec_path: str, index: int
) -> list[tuple[float, float, float, float]]:
    """``ties[].isolation_boxes`` (optional, issue #5343): a caller *assertion*
    that a substrate tap site inside a box sits in that box's own isolated
    body (deep n-well / isolated p-well) rather than the shared substrate.
    Same ``[left, bottom, right, top]`` micrometre shape and validation as
    ``tap_boxes``/``well_boxes``; the claim is graded ``checked_by_assertion``
    because nothing in the stream corroborates it. Omitted/``null`` -> ``[]``.
    """
    return _parse_um_boxes(entry, "isolation_boxes", spec_path, index)


#: Every recognised key of ``ties[].anchor`` (issue #9067).
_ANCHOR_KEYS = ("role", "box")


def _parse_anchor(
    entry: dict[str, Any], spec_path: str, index: int, stackup_names: list[str]
) -> dict[str, Any] | None:
    """``ties[].anchor`` (optional object, issue #9067): the caller's
    assertion that the ``stackup`` conductor named by ``role`` inside ``box``
    *is* this tie's ``net`` -- for a bias net no stream text names, which
    the label lookup cannot resolve. ``box`` is one ``[left, bottom, right,
    top]`` micrometre box, validated by :func:`_parse_um_box` exactly as
    each ``tap_boxes`` box is; ``role`` must name a ``stackup`` entry (a via
    is not a conductor the tie graph routes a net over, so it is rejected
    too). Omitted/``null`` -> ``None``: label lookup, pre-#9067 behaviour,
    byte-identical.

    Split out of :func:`_validate_ties` to keep that function under the
    repo's C901 complexity ratchet, as :func:`_parse_tap_boxes` is.

    What the box lands on is deliberately *not* checked here. Whether it
    overlaps a conductor at all, and only one net's worth, is a fact about
    the stream, and is a spec error at extraction instead
    (:func:`klayout_tools.erc_tie_anchor._anchor_nets`).
    """
    from ._paths import reject_unknown_keys
    from .erc_spec import ErcError  # deferred: erc_spec imports this module

    raw = entry.get("anchor")
    if raw is None:
        return None
    where = f"ties[{index}].anchor"
    if not isinstance(raw, dict):
        raise ErcError(
            f"spec '{spec_path}': {where} must be a JSON object with a 'role' "
            "and a 'box'"
        )
    reject_unknown_keys(raw, _ANCHOR_KEYS, spec_path, where, ErcError)
    role = raw.get("role")
    if not isinstance(role, str) or not role.strip() or role not in stackup_names:
        raise ErcError(
            f"spec '{spec_path}': {where}.role must name a 'stackup' entry "
            f"(got {role!r})"
        )
    box = raw.get("box")
    if box is None:
        raise ErcError(
            f"spec '{spec_path}': {where} must carry a 'box' naming where the "
            f"{role!r} conductor is ([left, bottom, right, top] micrometres)"
        )
    return {"role": role, "box": _parse_um_box(box, f"{where}.box", spec_path)}


def _tie_through(
    entry: dict[str, Any],
    connect_to: str,
    via_roles: dict[str, tuple[str, str]],
    spec_path: str,
    index: int,
) -> str | None:
    """``ties[].through``: resolve an optional contact by name against the
    validated via endpoints. Moved here from ``erc_spec.py`` (issue #9067,
    which needed the lines there) -- a pure move, no behaviour change.
    """
    from .erc_spec import ErcError  # deferred: erc_spec imports this module

    if "through" not in entry:
        return None
    name = entry["through"]
    field = f"spec '{spec_path}': ties[{index}].through"
    if not isinstance(name, str) or not name.strip() or name not in via_roles:
        raise ErcError(f"{field} must name a declared via (got {name!r})")
    if connect_to not in via_roles[name]:
        raise ErcError(
            f"{field} via {name!r} must include connect_to {connect_to!r} "
            "in its between roles"
        )
    return name


def _parse_tie_net(entry: dict[str, Any], spec_path: str, index: int) -> str:
    """``ties[].net`` (issue #9357): a JSON string naming **one** net,
    stripped.

    The natural spelling of "each well of this class may reach one of these
    nets" -- ``"net": ["VA", "VB"]`` -- is a spec error rather than a
    coerced label. Before that issue ``str(entry["net"])`` turned it into a
    search for a label literally named ``"['VA', 'VB']"``: the spec
    validated and the run reported ``erc.missing_tie`` on every well, with
    that string as the finding's ``net``. Each bias class is its own entry;
    a set-valued ``net`` is deliberately not supported.
    """
    from .erc_spec import ErcError  # deferred: erc_spec imports this module

    net = entry["net"]
    if not isinstance(net, str):
        raise ErcError(
            f"spec '{spec_path}': ties[{index}].net must be a string naming "
            f"one net (got {type(net).__name__})"
        )
    if not net.strip():
        raise ErcError(f"spec '{spec_path}': ties[{index}].net must be non-empty")
    return net.strip()


def validate_common_native_substrate(
    spec: dict[str, Any], spec_path: str, ties: list[dict[str, Any]]
) -> None:
    """Reject wrong types and incompatible explicit isolation assertions."""
    from .erc_spec import ErcError

    common = spec.get("common_native_substrate", False)
    if not isinstance(common, bool):
        raise ErcError(f"spec '{spec_path}': common_native_substrate must be a boolean")
    if common:
        for i, tie in enumerate(ties):
            if tie["isolation_boxes"]:
                raise ErcError(
                    f"spec '{spec_path}': common_native_substrate conflicts with "
                    f"ties[{i}].isolation_boxes"
                )


def grid_box(
    kdb_module: Any,
    box_um: tuple[float, float, float, float],
    dbu: float,
    field: str | None = None,
    *carried: str,
) -> Any:
    """The integer-dbu ``kdb.Box`` for a validated micrometre box -- every ERC
    box key converts through here (issue #9829).

    :func:`_parse_um_box` knows no ``dbu``, so it accepts any *finite*
    coordinate; whether the layout's grid can hold it is only decidable here.
    KLayout's coordinates are 32-bit, and it reports a value past them as
    three different exceptions: a ``TypeError`` ("Value out of range") for a
    moderate overflow such as ``1e12`` um, a bare ``RuntimeError`` wrapping an
    ``OverflowError`` for ``1e300`` um, and an ``OverflowError`` from
    ``round`` once ``coordinate / dbu`` is itself infinite. All three become
    an :class:`ErcError`, so ``klt erc`` ends in the error envelope instead of
    a traceback with an empty stdout. ``field`` names the spec key when the
    caller knows it; the box is always echoed. ``carried`` is what ``field``
    holds that the spec wrote -- a ``stackup`` name under
    ``expected_conductor_boxes`` (issue #10818) -- handed up the same way.

    :func:`~klayout_tools._layout.clip_box` stays as it is: other verbs share
    it and report their own failures.
    """
    from ._layout import clip_box
    from .erc_spec import ErcError  # deferred: erc_spec imports this module

    try:
        return clip_box(kdb_module, box_um, dbu)
    except (OverflowError, RuntimeError, TypeError) as exc:
        where = f"{field}: " if field else ""
        raise ErcError(
            f"{where}box {list(box_um)} um exceeds the layout grid range "
            f"(dbu {dbu:g} um); shrink it to coordinates the layout can hold",
            *carried,
        ) from exc


def _expected_conductor_region(
    kdb: Any,
    boxes: list[tuple[float, float, float, float]],
    dbu: float,
    field: str,
    *carried: str,
) -> Any:
    """The merged grid region of one role's expected footprint
    (``nets[].expected_conductor_boxes``, issue #9823): each box through
    :func:`grid_box`, and a box that rounds to no area on the layout grid is
    a spec error, never a silently missing one. Lives here rather than in
    :mod:`klayout_tools.erc`, which is at its size ceiling (issue #10818).

    ``field`` names the boxes in both messages; ``carried`` is the
    ``stackup`` name it holds, handed up with each error (issue #10818).
    """
    from .erc_spec import ErcError  # deferred: erc_spec imports this module

    region = kdb.Region()
    for index, box_um in enumerate(boxes):
        box = grid_box(kdb, box_um, dbu, f"{field}[{index}]", *carried)
        if box.left == box.right or box.bottom == box.top:
            raise ErcError(f"{field}[{index}] collapses on the layout grid", *carried)
        region.insert(box)
    return region.merged()

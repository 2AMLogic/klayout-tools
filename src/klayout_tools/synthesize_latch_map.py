"""``request.latch_map`` against the resolved Liberty (issue #4458): the
single-control keys of issue #11072, the control-pin ties of issue #11883,
and the step that checks every entry and writes the ``techmap`` rule file.

:mod:`klayout_tools.synthesize_driving_cell` reads the Liberty ``latch``
group and carries the plain ``positive``/``negative`` keys' checks; those
checks -- the cell exists, its enable polarity, its ``enable``/``data``/
``q`` pins -- run on a single-control entry too. This module adds what
``positive_reset``/``negative_reset``/``positive_set``/``negative_set``
need. A latch with a reset or a set infers as ``$_DLATCH_NP0_`` and
siblings, an ``R`` port the plain keys do not match, and its library cell
declares the control in a Liberty ``clear`` or ``preset``. Both the control
pin and its active level are read from there, as seen from ``q``, and
nothing is guessed: a cell whose control cannot be read is refused.

The same two attributes serve a plain key on a cell that *has* a control
(issue #11883): the primitive has no ``R`` to wire to it, so the rule holds
the pin at its inactive level instead and the scan no longer reports it
open. The rule file for every key is rendered here."""

from __future__ import annotations

import os
from typing import Any

from .liberty_parse import Group
from .synthesize_abc_stages import SynthesizeError
from .synthesize_driving_cell import (
    LATCH_MAP_CONTROL_KEYS,
    LATCH_MAP_POLARITIES,
    _cell_groups,
    _parse_liberty_or_none,
    _single_pin,
    latch_map_liberty_error,
    liberty_cell_names,
)
from .synthesize_script import _write_script_text

#: The Liberty ``latch`` attribute that forces the state variable to 0
#: (``clear``) or to 1 (``preset``), by that value.
_STATE_ATTRIBUTES = {0: "clear", 1: "preset"}

#: The two polarities of a ``$_DLATCH_<E><R><v>_`` primitive's ``R`` port:
#: the suffix letter and the level the control is active at.
_CONTROL_POLARITIES = (("N", "low"), ("P", "high"))

#: The Liberty ``latch`` attributes that name a control pin, in rule-file
#: order: the pins a plain entry ties (issue #11883) are read from both.
_CONTROL_ATTRIBUTES = ("clear", "preset")

#: The level a control pin is *inactive* at, by the level its Liberty
#: expression is active at: a pin the primitive has no signal for is held
#: there, so the latch never clears or sets (issue #11883).
_INACTIVE_LEVELS = {"negative": "high", "positive": "low"}

#: The Verilog constant a rule connects for a tie level.
_TIE_CONSTANTS = {"high": "1'b1", "low": "1'b0"}


def _latches(library: Group, cell: str) -> list[Group]:
    """The cell's ``latch`` groups, across every ``cell`` group of its name."""
    return [
        latch
        for group in _cell_groups(library, cell)
        for latch in group.children("latch")
    ]


def _pin_function(library: Group, cell: str, pin: str) -> str:
    """The ``function`` the cell's ``pin`` group of that name declares, or
    ``""`` when none does."""
    return next(
        (
            group.attributes.get("function", "")
            for cell_group in _cell_groups(library, cell)
            for group in cell_group.children("pin")
            if group.args and group.args[0] == pin
        ),
        "",
    )


def _q_inverted(library: Group, cell: str, q: str) -> bool | None:
    """Whether ``q`` carries the complement of the latch state variable,
    which swaps ``clear`` and ``preset`` as seen from ``q`` (issue #11072):
    read from the pin's ``function`` against the ``latch`` group's
    ``IQ, IQ_N`` arguments. ``"IQ2"``, or no ``function`` at all, is not
    inverted; ``"IQN2"``, ``"!IQ2"`` and ``"IQ2'"`` are. ``None`` for a
    ``function`` that does not reduce to one pin: an effect this reader
    must not guess."""
    function = _pin_function(library, cell, q)
    if not function:
        return False
    parsed = _single_pin(function)
    if parsed is None:
        return None
    name, polarity = parsed
    complement = next(
        (latch.args[1] for latch in _latches(library, cell) if len(latch.args) > 1),
        None,
    )
    return (polarity == "positive") if name == complement else (polarity == "negative")


def _control_pin(library: Group, cell: str, attribute: str) -> tuple[str, str] | None:
    """The ``(pin, polarity)`` the cell's ``latch`` groups name in ``clear``
    or ``preset``, where every group that declares it reduces to the same
    single pin; ``None`` when it is absent, compound or disagreed."""
    pins: set[tuple[str, str]] = set()
    for latch in _latches(library, cell):
        pin = _single_pin(latch.attributes.get(attribute, ""))
        if pin is not None:
            pins.add(pin)
    return next(iter(pins)) if len(pins) == 1 else None


def _declared(library: Group, cell: str, attribute: str) -> str | None:
    """The expression the cell's first ``latch`` group to declare
    ``attribute`` gives it, or ``None`` when none does."""
    return next(
        (
            latch.attributes[attribute]
            for latch in _latches(library, cell)
            if attribute in latch.attributes
        ),
        None,
    )


def _source_attribute(kind: str, inverted: bool) -> str:
    """The ``latch`` attribute whose control forces ``q`` to the ``kind``'s
    value: ``clear`` for a reset and ``preset`` for a set, as the state
    variable sees them, swapped where ``q`` carries its complement."""
    value = 1 if (kind == "set") != inverted else 0
    return _STATE_ATTRIBUTES[value]


def _unreadable_control(
    key: str, in_cell: str, library: Group, cell: str, source: str, other: str
) -> str:
    """The refusal for a cell whose needed control :func:`_control_pin` could
    not read (issue #11072): the wrong kind -- it declares only the other
    control -- an expression that is not a single pin, or no control at
    all."""
    polarity, kind = LATCH_MAP_CONTROL_KEYS[key]
    other_kind = "set" if kind == "reset" else "reset"
    where = f"request.latch_map.{key}"
    source_expr = _declared(library, cell, source)
    other_expr = _declared(library, cell, other)
    if source_expr is None and other_expr is not None:
        return (
            f"{where}.cell has no latch {source} in {in_cell}, only {other} "
            f"'{other_expr}', so its control {other_kind}s the latch; map this "
            f"cell under '{polarity}_{other_kind}' or name a latch with a {source}"
        )
    if source_expr is not None:
        return (
            f"{where}.cell has latch {source} '{source_expr}' in {in_cell}, which "
            f"names no single pin; latch_map cannot tell which pin {kind}s the "
            f"latch or at what level, so name a latch whose {source} is a single "
            "pin (PIN, !PIN or PIN')"
        )
    return (
        f"{where}.cell has no latch {source} or {other} in {in_cell}, so latch_map "
        f"cannot tell which pin {kind}s the latch; '{key}' needs a latch with a "
        f"single-pin {source} -- for a latch with neither, use the '{polarity}' key"
    )


def _control_error(
    key: str, entry: dict[str, Any], library: Group, basename: str
) -> str | None:
    """The message refusing ``entry`` under the single-control ``key``, or
    ``None``. The Liberty control that gives the ``kind`` at ``q`` must be
    one readable pin -- not the wrong kind, not compound, not absent; the
    cell must declare no other control, which the rule would leave
    unconnected; and the entry's ``kind`` must name that pin."""
    kind = LATCH_MAP_CONTROL_KEYS[key][1]
    where = f"request.latch_map.{key}"
    cell = entry["cell"]
    in_cell = f"cell '{cell}' in the resolved liberty '{basename}'"
    inverted = _q_inverted(library, cell, entry["q"])
    if inverted is None:
        return (
            f"{where}.q '{entry['q']}' has function "
            f"'{_pin_function(library, cell, entry['q'])}' in {in_cell}, which "
            f"names no single pin; latch_map reads the {kind} against the latch "
            "state variable, so q must carry it or its complement"
        )
    source = _source_attribute(kind, inverted)
    other = _source_attribute(kind, not inverted)
    pin = _control_pin(library, cell, source)
    if pin is None:
        return _unreadable_control(key, in_cell, library, cell, source, other)
    other_expr = _declared(library, cell, other)
    if other_expr is not None:
        return (
            f"{where}.cell has both latch {source} "
            f"('{_declared(library, cell, source)}') and {other} ('{other_expr}') "
            f"in the resolved liberty '{basename}'; latch_map connects only the "
            f"{kind}, so the cell's {other} pin would be left unconnected -- name "
            f"a latch with a {source} and no {other}"
        )
    if entry[kind] != pin[0]:
        return (
            f"{where}.{kind} '{entry[kind]}' is not the {kind} pin of {in_cell} "
            f"(its latch {source} is '{_declared(library, cell, source)}'); "
            f"latch_map.{kind} must name that pin"
        )
    return None


def latch_control_liberty_error(
    latch_map: dict[str, dict[str, Any]], liberty_path: str
) -> str | None:
    """The message refusing the first single-control ``latch_map`` entry
    (issue #11072) the resolved liberty rejects, or ``None`` when the map
    has none or every one is acceptable. Such a key cannot be served
    without the Liberty -- the control pin and its level are read from it,
    never guessed -- so an unreadable liberty is refused here, where the
    plain keys' checks (:func:`latch_map_liberty_error`) are only
    skipped."""
    library = _parse_liberty_or_none(liberty_path)
    basename = os.path.basename(liberty_path)
    for key, entry in latch_map.items():
        if key not in LATCH_MAP_CONTROL_KEYS:
            continue
        if library is None:
            polarity, kind = LATCH_MAP_CONTROL_KEYS[key]
            return (
                f"request.latch_map.{key} needs the resolved liberty '{basename}' "
                f"to read cell '{entry['cell']}': the {kind} pin and its active "
                "level come from its latch clear/preset and must not be guessed, "
                "but the liberty could not be read -- fix the liberty, or use "
                f"the '{polarity}' key for a latch without a {kind}"
            )
        problem = _control_error(key, entry, library, basename)
        if problem is not None:
            return problem
    return None


def latch_control_ties(
    library: Group, cell: str, entry: dict[str, Any]
) -> dict[str, str]:
    """``{pin: level}`` of the control pins a plain ``entry``'s rule holds at
    their inactive level (issue #11883): every pin the cell's ``latch``
    groups name as a single-pin ``clear`` or ``preset``, at the level that
    control is not active at -- ``"high"`` for ``"!RESET_B"``, ``"low"``
    for ``"R"``. The plain primitive has no signal for either, so tying is
    the one wiring that keeps the latch's enable, data and ``q`` behaviour.
    A pin the entry already maps (``enable``, ``data``, ``q``) is left to
    it, and a control that is not one pin, or one pin named as both a
    ``clear`` and a ``preset``, is not tied rather than guessed: it stays an
    open input for the scan to report."""
    mapped = (entry["enable"], entry["data"], entry["q"])
    ties: dict[str, str] = {}
    for attribute in _CONTROL_ATTRIBUTES:
        control = _control_pin(library, cell, attribute)
        if control is None:
            continue
        pin, active = control
        if pin in mapped:
            continue
        if pin in ties:
            del ties[pin]
        else:
            ties[pin] = _INACTIVE_LEVELS[active]
    return ties


def latch_map_ties(
    latch_map: dict[str, dict[str, Any]], liberty_path: str
) -> dict[str, dict[str, str]]:
    """``{key: {pin: level}}`` for every plain ``latch_map`` key whose cell
    has a control pin to tie (issue #11883), by :func:`latch_control_ties`
    against the liberty at ``liberty_path``. A single-control key wires its
    own control and is refused a second one, so it never appears; nor does
    a liberty that cannot be read, which yields nothing to tie from."""
    library = _parse_liberty_or_none(liberty_path)
    if library is None:
        return {}
    return {
        key: ties
        for key, entry in latch_map.items()
        if key in LATCH_MAP_POLARITIES
        and (ties := latch_control_ties(library, entry["cell"], entry))
    }


def _enable_wiring(key: str, entry: dict[str, Any]) -> tuple[list[str], str]:
    """``(lines, connection)`` for a rule's enable, the cell's enable-pin
    connection last. An entry with ``invert_enable`` (issue #9411) names a
    library latch of the opposite enable polarity, so its rule feeds the
    primitive's ``E`` through a Yosys ``$_NOT_`` before the cell's enable
    pin; the later ``abc -liberty`` pass maps that gate onto a library
    inverter (verified live against gf180mcu: ``$_DLATCH_N_`` + ``latq_1``
    leaves ``latq_1`` with ``E`` driven by a ``clkinv_1`` of the original
    enable). Without the flag there are no lines and the direct connection,
    so the pre-#9411 rule is unchanged. The wire and cell names avoid the
    ``_TECHMAP_`` prefix, which ``techmap`` reserves for its own
    directives."""
    if entry.get("invert_enable") is not True:
        return [], f".{entry['enable']}(E)"
    return [
        f"  // request.latch_map.{key}.invert_enable (issue #9411): the",
        "  // library latch has the opposite enable polarity, so E is",
        "  // inverted; abc -liberty maps $_NOT_ onto a library inverter.",
        "  wire enable_inv;",
        "  \\$_NOT_ enable_inverter (.A(E), .Y(enable_inv));",
    ], f".{entry['enable']}(enable_inv)"


def latch_map_techmap_text(
    latch_map: dict[str, dict[str, Any]],
    ties: dict[str, dict[str, str]] | None = None,
) -> str:
    """The Yosys ``techmap`` rule file for ``latch_map`` (issue #4458): one
    module per mapped polarity, instantiating the library latch in place of
    the ``$_DLATCH_*_`` primitive (ports ``E``/``D``/``Q``), its enable
    wired by :func:`_enable_wiring`. ``ties`` (issue #11883), a plain key's
    :func:`latch_control_ties`, adds each control pin as a constant
    connection at its inactive level -- ``.RESET_B(1'b1)`` -- which the
    script's later ``hilomap`` gives a tie cell where the library has one.
    Only the plain ``positive``/``negative`` keys are written here, and a
    map using only those yields the pre-#11072 text byte for byte; the
    single-control keys' rules follow it
    (:func:`latch_control_techmap_text`)."""
    chunks = ["// Generated by klt synthesize from request.latch_map (issue #4458)\n"]
    for polarity, primitive in LATCH_MAP_POLARITIES.items():
        entry = latch_map.get(polarity)
        if entry is None:
            continue
        lines = [f"module \\{primitive} (input E, input D, output Q);"]
        wiring, enable = _enable_wiring(polarity, entry)
        lines += wiring
        tied = "".join(
            f", .{pin}({_TIE_CONSTANTS[level]})"
            for pin, level in (ties or {}).get(polarity, {}).items()
        )
        lines += [
            f"  {entry['cell']} _TECHMAP_REPLACE_ ({enable}, "
            f".{entry['data']}(D), .{entry['q']}(Q){tied});",
            "endmodule",
        ]
        chunks.append("\n".join(lines) + "\n")
    return "\n".join(chunks)


def latch_control_techmap_text(
    latch_map: dict[str, dict[str, Any]], liberty_path: str
) -> str:
    """The ``techmap`` rules for ``latch_map``'s single-control keys (issue
    #11072), to follow :func:`latch_map_techmap_text`'s text: for each key
    one module per polarity of its primitive's ``R`` port (ports
    ``E``/``D``/``R``/``Q``), the library latch with ``R`` wired straight
    to the control pin where the two are active at the same level and
    through a ``$_NOT_`` where they are not. Empty for a map with no such
    key, so the pre-#11072 file is unchanged."""
    library = _parse_liberty_or_none(liberty_path)
    if library is None:
        return ""
    rules = []
    for key, entry in latch_map.items():
        if key in LATCH_MAP_CONTROL_KEYS:
            rule = _control_rules(key, entry, library)
            if rule:
                rules.append(rule)
    return "".join(f"\n{rule}" for rule in rules)


def _control_rules(key: str, entry: dict[str, Any], library: Group) -> str:
    """``key``'s two rule-file modules, one per polarity of its primitive's
    ``R`` port and a blank line between them; the cell's control level is
    the one :func:`latch_control_liberty_error` has already read. Nothing
    for a control this Liberty does not yield: validation refuses such an
    entry, so this only leaves the latch unmapped rather than guess."""
    polarity, kind = LATCH_MAP_CONTROL_KEYS[key]
    cell = entry["cell"]
    source = _source_attribute(kind, _q_inverted(library, cell, entry["q"]) is True)
    pin = _control_pin(library, cell, source)
    if pin is None:
        return ""
    rules = []
    for letter, primitive_level in _CONTROL_POLARITIES:
        primitive = f"$_DLATCH_{polarity[0].upper()}{letter}{int(kind == 'set')}_"
        rules.append(_rule(primitive, key, entry, kind, pin[1], primitive_level))
    return "\n".join(rules)


def _rule(
    primitive: str,
    key: str,
    entry: dict[str, Any],
    kind: str,
    cell_level: str,
    primitive_level: str,
) -> str:
    """One rule-file module: the cell in place of ``primitive``, its enable
    wired by :func:`_enable_wiring` and ``R`` wired straight to the control
    pin where the cell's control is active at the primitive's level, through
    a ``$_NOT_`` where it is not (``abc -liberty`` maps that gate onto a
    library inverter, as for ``invert_enable``)."""
    lines = [f"module \\{primitive} (input E, input D, input R, output Q);"]
    wiring, enable = _enable_wiring(key, entry)
    lines += wiring
    control = f".{entry[kind]}(R)"
    if (cell_level == "negative") != (primitive_level == "low"):
        cell_active = "low" if cell_level == "negative" else "high"
        lines += [
            f"  // request.latch_map.{key} (issue #11072): the primitive's",
            f"  // {kind} is active-{primitive_level} and the library latch's",
            f"  // {kind} pin '{entry[kind]}' is active-{cell_active}, so R is",
            "  // inverted; abc -liberty maps $_NOT_ onto a library inverter.",
            f"  wire {kind}_inv;",
            f"  \\$_NOT_ {kind}_inverter (.A(R), .Y({kind}_inv));",
        ]
        control = f".{entry[kind]}({kind}_inv)"
    lines += [
        f"  {entry['cell']} _TECHMAP_REPLACE_ ({enable}, .{entry['data']}(D), "
        f".{entry['q']}(Q), {control});",
        "endmodule",
    ]
    return "\n".join(lines) + "\n"


def _validate_latch_map_against_liberty(
    latch_map: dict[str, dict[str, Any]], liberty_path: str
) -> dict[str, Any]:
    """Reject a ``latch_map`` entry the resolved liberty refuses -- a cell it
    does not define (#4458), a wrong-polarity latch (#9215; with
    ``invert_enable`` the cell must be of the *opposite* polarity, #9411), or
    a pin the cell lacks or uses in another role (#9245) -- and return the
    response's ``latch_map`` block; with no cell list every check is skipped
    (``validated: false``). A single-control key (issue #11072) is the one
    exception: it cannot be served without the Liberty, so it is refused
    rather than left unchecked (:func:`latch_control_liberty_error`).

    A plain entry whose cell has a control pin gains ``ties`` on its
    ``mapped`` echo (issue #11883), ``{pin: level}`` by
    :func:`latch_map_ties`, so the caller can identify the effective tie;
    an entry with nothing to tie echoes exactly the request, as before."""
    cell_names = liberty_cell_names(liberty_path)
    if cell_names is not None:
        problem = latch_map_liberty_error(latch_map, liberty_path)
        if problem is not None:
            raise SynthesizeError(problem)
    problem = latch_control_liberty_error(latch_map, liberty_path)
    if problem is not None:
        raise SynthesizeError(problem)
    mapped = {key: dict(entry) for key, entry in latch_map.items()}
    for key, ties in latch_map_ties(latch_map, liberty_path).items():
        mapped[key]["ties"] = ties
    return {
        "mapped": mapped,
        "validated": cell_names is not None,
        "techmap_path": None,
    }


def _prepare_latch_map(
    latch_map: dict[str, dict[str, Any]] | None,
    liberty_path: str,
    output_dir: str,
    hdl_toplevel: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate ``latch_map`` against the liberty and write its techmap file
    (issue #4458); ``(report, techmap_path)``, both ``None`` without one.
    The rule file takes the control-pin ties the report echoes (issue
    #11883), so the two cannot disagree."""
    if latch_map is None:
        return None, None
    report = _validate_latch_map_against_liberty(latch_map, liberty_path)
    ties = {
        key: entry["ties"] for key, entry in report["mapped"].items() if "ties" in entry
    }
    techmap_path = os.path.join(output_dir, f"{hdl_toplevel}_latch_map.v")
    _write_script_text(
        techmap_path,
        latch_map_techmap_text(latch_map, ties)
        + latch_control_techmap_text(latch_map, liberty_path),
    )
    return report, techmap_path

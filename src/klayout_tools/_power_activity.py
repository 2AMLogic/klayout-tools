"""Shared ``constraints.power_activity`` validation / Tcl / response helpers.

Issue #3744 (``klt sta``) and issue #4914 (``klt place-and-route``) share one
implementation so both verbs validate and report power activity identically.

Issue #9590 adds ``klt sta``'s per-pin ``constraints.power_activity_pins`` as
an alternative to the pair. ``klt sta`` validates both fields through
:func:`validate_sta_power_activity`, which returns the global pair or a
``{"pins": [...]}`` mapping; the emitters and :func:`power_basis_block` read
that one mapping, so a mapping without ``"pins"`` -- everything ``klt
place-and-route`` ever builds -- behaves exactly as before.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from ._tcl import tcl_literal

POWER_ACTIVITY_KEYS = ("activity", "duty")
POWER_PIN_ENTRY_KEYS = ("pins", *POWER_ACTIVITY_KEYS)

_PINS_FIELD = "constraints.power_activity_pins"


def check_power_number(
    field: str, key: str, number: Any, error: type[Exception]
) -> float:
    """One ``activity`` (a finite number ``>= 0``) or ``duty`` (a finite
    number in ``[0, 1]``) value at ``<field>.<key>``; booleans and
    non-finite numbers are rejected. Shared by the global pair and every
    per-pin entry so both read the same bounds."""
    if not is_finite_number(number):
        raise error(f"{field}.{key} must be a finite number")
    if number < 0 or (key == "duty" and number > 1):
        bound = ">= 0" if key == "activity" else "in [0, 1]"
        raise error(f"{field}.{key} must be {bound}, got {number}")
    return float(number)


def validate_power_activity(
    constraints: dict[str, Any], error: type[Exception] = ValueError
) -> dict[str, float] | None:
    """Validate ``constraints.power_activity`` (issue #3744), returning the
    validated ``{"activity"?: float, "duty"?: float}`` mapping, or ``None``
    when omitted or ``null`` (no ``set_power_activity`` is emitted and the
    generated script is unchanged).

    The value must be a non-empty JSON object with only the keys
    ``activity`` (a finite number ``>= 0``) and ``duty`` (a finite number in
    ``[0, 1]``). Booleans, non-finite numbers, unknown keys and a non-object
    are request errors that name the offending field.
    """
    value = constraints.get("power_activity")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise error(
            "constraints.power_activity must be an object with 'activity' and/or 'duty'"
        )
    unknown = sorted(set(value) - set(POWER_ACTIVITY_KEYS))
    if unknown:
        raise error(
            "constraints.power_activity has unknown key(s): "
            + ", ".join(unknown)
            + " (allowed: activity, duty)"
        )
    if not value:
        raise error(
            "constraints.power_activity must give at least one of 'activity' and 'duty'"
        )
    return {
        key: check_power_number("constraints.power_activity", key, value[key], error)
        for key in POWER_ACTIVITY_KEYS
        if key in value
    }


def _validate_pin_names(
    where: str, names: Any, seen: set[str], error: type[Exception]
) -> list[str]:
    """The literal ``pins`` of one ``power_activity_pins`` entry: a non-empty
    list of non-empty strings with no surrounding whitespace or control
    characters. A pin already named by this request (in this entry or an
    earlier one) is rejected: two entries giving one pin different numbers
    would leave the winner to the engine's statement order. Whether each name
    is an instance pin is checked inside the engine session
    (:func:`_pin_override_lines`)."""
    if not isinstance(names, list) or not names:
        raise error(f"{where}.pins must be a non-empty list of pin names")
    for name in names:
        if not isinstance(name, str) or not name or name != name.strip():
            raise error(
                f"{where}.pins entries must be non-empty pin-name strings "
                f"without leading/trailing whitespace (got {name!r})"
            )
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
            raise error(f"{where}.pins entry {name!r} contains a control character")
        if name in seen:
            raise error(f"{_PINS_FIELD} must not repeat a pin ({name!r})")
        seen.add(name)
    return list(names)


def _validate_pin_entry(
    where: str, entry: Any, seen: set[str], error: type[Exception]
) -> dict[str, Any]:
    """One ``{pins, activity?, duty?}`` entry, with at least one of
    ``activity``/``duty`` (the same bounds as the global pair)."""
    if not isinstance(entry, dict):
        raise error(f"{where} must be an object with 'pins' and 'activity'/'duty'")
    unknown = sorted(set(entry) - set(POWER_PIN_ENTRY_KEYS), key=str)
    if unknown:
        raise error(
            f"{where} has unknown key(s): "
            + ", ".join(map(str, unknown))
            + " (allowed: pins, activity, duty)"
        )
    if "pins" not in entry:
        raise error(f"{where}.pins is required")
    if not any(key in entry for key in POWER_ACTIVITY_KEYS):
        raise error(f"{where} must give at least one of 'activity' and 'duty'")
    out: dict[str, Any] = {
        "pins": _validate_pin_names(where, entry["pins"], seen, error)
    }
    for key in POWER_ACTIVITY_KEYS:
        if key in entry:
            out[key] = check_power_number(where, key, entry[key], error)
    return out


def validate_power_activity_pins(
    constraints: dict[str, Any], error: type[Exception] = ValueError
) -> list[dict[str, Any]] | None:
    """Validate ``constraints.power_activity_pins`` (issue #9590), returning
    the validated ``[{"pins": [str, ...], "activity"?: float, "duty"?:
    float}, ...]`` list in request order, or ``None`` when omitted or
    ``null`` (nothing is emitted and the generated script is unchanged).

    The value must be a non-empty list; each entry names its literal pins
    and gives at least one of ``activity``/``duty``. Any other shape -- an
    empty list, an entry missing ``pins`` or both numbers, an unknown key, a
    boolean/non-finite/out-of-range number, an empty or repeated pin name --
    is a request error naming the offending field.
    """
    value = constraints.get("power_activity_pins")
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        raise error(
            f"{_PINS_FIELD} must be a non-empty list of "
            "{pins, activity, duty} objects"
        )
    seen: set[str] = set()
    return [
        _validate_pin_entry(f"{_PINS_FIELD}[{index}]", entry, seen, error)
        for index, entry in enumerate(value)
    ]


def validate_sta_power_activity(
    constraints: dict[str, Any], error: type[Exception] = ValueError
) -> dict[str, Any] | None:
    """``klt sta``'s power-activity request (issue #9590): either the global
    ``constraints.power_activity`` pair (:func:`validate_power_activity`) or
    the per-pin ``constraints.power_activity_pins`` list
    (:func:`validate_power_activity_pins`, returned as ``{"pins": [...]}``).
    ``None`` when neither field was given; without ``power_activity_pins``
    this is exactly :func:`validate_power_activity`'s result.

    The two fields are mutually exclusive. Measured on the pinned engine
    (OpenROAD 26Q3-1510): once a ``set_power_activity -global`` is in force,
    OpenSTA ignores every ``-pins`` activity -- before or after it -- so the
    combination would report the global-only ``estimated_power_mw`` while
    ``power_basis`` listed overrides that never applied."""
    pair = validate_power_activity(constraints, error)
    pins = validate_power_activity_pins(constraints, error)
    if pins is None:
        return pair
    if pair is not None:
        raise error(
            f"constraints.power_activity and {_PINS_FIELD} are mutually "
            "exclusive: the engine ignores per-pin activity once a global "
            "pair is set, so the overrides would not change "
            "estimated_power_mw -- give one or the other"
        )
    return {"pins": pins}


def _activity_flags(spec: dict[str, Any]) -> str:
    """The `` -activity a -duty d`` flags ``spec`` actually carries."""
    return "".join(
        f" -{key} {spec[key]!r}" for key in POWER_ACTIVITY_KEYS if key in spec
    )


def _pin_override_lines(entries: list[dict[str, Any]] | None) -> list[str]:
    """One ``set_power_activity -pins`` per ``power_activity_pins`` entry
    (issue #9590); nothing without any, so an unrequested session is
    byte-identical.

    OpenSTA's ``-pins`` ignores a name it cannot resolve with only a
    ``STA-0363`` *warning* (and rejects a top-level port outright), which
    would leave ``estimated_power_mw`` computed without an override
    ``power_basis`` still claims. So every requested pin is first resolved by
    exact full name, and the session stops with a bracketed ``[ERROR ...]``
    line -- which the engine-failure message surfaces -- before any override
    is applied. The resolved pin objects, not the names, then go to ``-pins``.

    The resolution is bounded to the requested names (issue #9601): one
    ``get_pins -quiet <name>`` each, accepted only when it returns exactly one
    pin *whose full name is the requested string*, so a glob or a port name is
    never accepted (a port matches no pin; a glob returns several, or one
    whose full name differs). That is O(requested names) where enumerating
    every pin of the design was O(pins) per corner session (measured 3.6 s at
    750k pins). A name that lookup does not accept is decided against a dict
    of the design's pins keyed by exact full name, built by one
    ``get_pins -hierarchical *`` the first time it is needed -- never for a
    request whose names all resolve. The fallback is what keeps the exact-name
    semantics: ``get_pins`` reads a name starting with ``-`` as an option (a
    raw ``STA-0562`` engine error) and a ``*``/``?`` in a real instance name as
    a wildcard that can match its siblings too, so the lookup alone would
    crash on, or wrongly reject, a pin the exact lookup accepts. Such a name
    is never handed to ``get_pins`` (the engine prints its ``[ERROR STA-0562]``
    even when the call is ``catch``-ed, and that line would replace
    ``KLT-POWER-PINS`` in the failure message); it goes straight to the dict.
    """
    if not entries:
        return []
    names = " ".join(tcl_literal(name) for entry in entries for name in entry["pins"])
    message = (
        "\\[ERROR KLT-POWER-PINS\\] constraints.power_activity_pins: no "
        "instance pin named exactly [join $klt_power_missing {, }] in the "
        "design (pins are 'instance/PIN'; top-level ports, globs and bus "
        "ranges are not accepted)"
    )
    lines = [
        "set klt_power_pins [dict create]",
        "set klt_power_missing {}",
        f"foreach klt_power_name [list {names}] {{",
        '    if {[string index $klt_power_name 0] ne "-"',
        "            && ![catch {get_pins -quiet $klt_power_name} klt_power_hits]",
        "            && [llength $klt_power_hits] == 1",
        "            && [get_full_name [lindex $klt_power_hits 0]]"
        " eq $klt_power_name} {",
        "        dict set klt_power_pins $klt_power_name [lindex $klt_power_hits 0]",
        "        continue",
        "    }",
        "    if {![info exists klt_power_all]} {",
        "        set klt_power_all [dict create]",
        "        foreach klt_power_pin [get_pins -hierarchical *] {",
        "            dict set klt_power_all [get_full_name $klt_power_pin]"
        " $klt_power_pin",
        "        }",
        "    }",
        "    if {[dict exists $klt_power_all $klt_power_name]} {",
        "        dict set klt_power_pins $klt_power_name"
        " [dict get $klt_power_all $klt_power_name]",
        "    } else {",
        "        lappend klt_power_missing $klt_power_name",
        "    }",
        "}",
        "if {[llength $klt_power_missing] > 0} {",
        f'    puts stderr "{message}"',
        "    exit 1",
        "}",
    ]
    for entry in entries:
        pins = " ".join(
            f"[dict get $klt_power_pins {tcl_literal(name)}]" for name in entry["pins"]
        )
        lines.append(f"set_power_activity -pins [list {pins}]{_activity_flags(entry)}")
    return lines


def power_activity_lines(power_activity: dict[str, Any] | None) -> list[str]:
    """The ``set_power_activity -global`` command (issue #3744) for a
    validated ``constraints.power_activity``, or the per-pin overrides
    (issue #9590) for a validated ``constraints.power_activity_pins`` --
    never both, see :func:`validate_sta_power_activity`; empty when none was
    requested, leaving OpenSTA's built-in default activity in force. Pins no
    entry names keep that default."""
    if not power_activity:
        return []
    flags = _activity_flags(power_activity)
    lines = [f"set_power_activity -global{flags}"] if flags else []
    return lines + _pin_override_lines(power_activity.get("pins"))


def power_basis_block(
    power_activity: dict[str, Any] | None, has_spef: bool
) -> dict[str, Any]:
    """The ``power_basis`` response block (issue #3744): what
    ``estimated_power_mw`` was computed under. ``engine_default`` carries
    ``null`` activity/duty rather than a guessed numeric default; a
    ``power_activity`` with only one key leaves the other ``null``.

    With per-pin overrides (issue #9590) ``activity_source`` is ``"pins"``
    (the engine default underneath, so ``activity``/``duty`` stay ``null``)
    and an additive ``pin_overrides`` object lists the requested pins; the
    key is absent when none were requested."""
    given = power_activity or {}
    pins = given.get("pins")
    source = "pins" if pins else "global" if power_activity else "engine_default"
    block: dict[str, Any] = {
        "activity_source": source,
        "activity": given.get("activity"),
        "duty": given.get("duty"),
        "parasitics": "spef_annotated" if has_spef else "estimate_only",
    }
    if pins:
        names = [name for entry in pins for name in entry["pins"]]
        block["pin_overrides"] = {"count": len(names), "pins": names}
    return block

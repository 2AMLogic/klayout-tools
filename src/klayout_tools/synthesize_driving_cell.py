"""Resolve standard-cell exclusions for synthesis and place-and-route, and
carry ``latch_map``'s Liberty side: the latch-polarity check (issue #9215,
with the ``invert_enable`` opt-in of issue #9411), the pin checks (issue
#9245), and the ``techmap`` rule file (issue #4458). The single-control
keys of issue #11072 build on the key tables and checks here in
:mod:`klayout_tools.synthesize_latch_map`."""

import os
import re
from fnmatch import fnmatchcase
from typing import Any

from .liberty_parse import Group, LibertyParseError, parse_liberty_text

#: Per-cell-library ``abc -dont_use`` glob list: the non-logic cell classes
#: a real flow keeps out of a mapped netlist. Same sourcing discipline as
#: ``synthesize.py``'s :data:`_ABC_CONSTR_INPUTS` -- each entry is ORFS's own
#: ``DONT_USE_CELLS`` for that platform, cross-checked against the installed
#: liberty's actual cell list (read 2026-08-12 from
#: ``The-OpenROAD-Project/OpenROAD-flow-scripts`` @ ``master``):
#:
#: - ``sky130_fd_sc_hd`` -> ``sky130_fd_sc_hd__lpflow_*`` (multi-power-domain
#:   isolation/level-shifter/decap cells) and ``sky130_fd_sc_hd__probe*``
#:   (test-probe cells with metal shapes on every layer).
#:   ``platforms/sky130hd/config.mk`` spells its ``DONT_USE_CELLS`` out as
#:   36 explicit cell names with exactly that intent (its own comment: "The
#:   *probe* are for inserting probe points and have metal shapes on all
#:   layers. *lpflow* cells are for multi-power domains"). Verified against
#:   the installed ``sky130_fd_sc_hd__tt_025C_1v80.lib``: the two globs
#:   above match **exactly** those 36 cells -- no cell ORFS excludes is
#:   missed, and no additional cell is caught (set difference empty in both
#:   directions). Globs are used rather than the 36 names because
#:   ``abc -dont_use`` supports them ("supports simple glob patterns in the
#:   cell name", ``help abc``) and because they stay correct if a future
#:   open_pdks release adds another ``lpflow_``/``probe`` cell.
#: - ``gf180mcu_fd_sc_mcu9t5v0`` -> **deliberately absent**, and this is the
#:   one place this table does not simply mirror ORFS. That platform's
#:   ``DONT_USE_CELLS = *_1`` (``platforms/gf180/config.mk``) excludes every
#:   *minimum-drive* cell in the library -- 62 of the installed
#:   ``gf180mcu_fd_sc_mcu9t5v0__tt_025C_5v00.lib``'s 229 cells -- which is a
#:   drive-strength policy for P&R congestion ("Dont use cells to ease
#:   congestion", that `config.mk`'s own comment), not the "keep non-logic
#:   cells out of the netlist" exclusion this table exists for. The QoR
#:   survey section 3.2 flags exactly this asymmetry and warns that the two
#:   libraries must not be given the same treatment by analogy; measured
#:   live here rather than assumed (issue #807, 8x8 multiplier, Yosys
#:   0.68+48): applying it costs **+31% area** (9217.96 -> 12119.39 um^2)
#:   and **+12% delay** (6150.64 -> 6887.58 ps) against the same run with
#:   ``-constr`` and no exclusions. Every logic function does keep a
#:   higher-drive variant (zero functions lost entirely, checked live), so
#:   the exclusion is *safe* -- it is simply not a QoR win at this stage of
#:   the flow, and a synthesis-time default that costs a third of the area
#:   for a congestion benefit no step of this command can observe would be a
#:   guess dressed as sourcing. gf180 still gets its ``-constr`` entry in
#:   ``synthesize.py``'s :data:`_ABC_CONSTR_INPUTS`; a caller wanting ORFS's
#:   P&R-oriented exclusion can be served
#:   later by an explicit request field, measured on its own terms.
#: - ``sg13g2_stdcell`` (issue #1784) -> the five literal cell names IHP's
#:   own LibreLane platform config names as its
#:   ``SYNTH_EXCLUDED_CELL_FILE``
#:   (``libs.tech/librelane/sg13g2_stdcell/synth_exclude.cells``,
#:   IHP-Open-PDK v0.3.0): ``sg13g2_lgcp_1``, ``sg13g2_sighold``,
#:   ``sg13g2_slgcp_1``, ``sg13g2_sdfbbp_1``, ``sg13g2_dfrbp_2`` -- clock-
#:   gate/scan/sign-hold sequential cells this PDK's own flow keeps out of
#:   mapping, the same "keep non-logic/special-purpose cells out of the
#:   netlist" intent as the sky130hd entry above (not a drive-strength
#:   policy like gf180mcu's deliberately-omitted one). ``abc -dont_use``'s
#:   glob support degrades gracefully to an exact match for a pattern with
#:   no wildcard, so these plain cell names are passed through unchanged
#:   rather than turned into an invented glob.
#: - ``sg13cmos5l_stdcell`` (issue #11776) -> the five names in
#:   ``ihp-sg13cmos5l/libs.tech/librelane/sg13cmos5l_stdcell/
#:   synth_exclude.cells`` (IHP-Open-PDK commit ``f7bca32694fe``, identical
#:   at v.0.4.0), each defined in that commit's
#:   ``sg13cmos5l_stdcell_typ_1p20V_25C.lib``. The same cell classes as the
#:   ``sg13g2`` list above.
#:
#: A ``cell_library`` with no entry gets no ``-dont_use`` flags at all --
#: this command's pre-#807 behaviour -- rather than a guessed exclusion.
ABC_DONT_USE_GLOBS: dict[str, tuple[str, ...]] = {
    "sky130_fd_sc_hd": (
        "sky130_fd_sc_hd__lpflow_*",
        "sky130_fd_sc_hd__probe*",
    ),
    "sg13g2_stdcell": (
        "sg13g2_lgcp_1",
        "sg13g2_sighold",
        "sg13g2_slgcp_1",
        "sg13g2_sdfbbp_1",
        "sg13g2_dfrbp_2",
    ),
    "sg13cmos5l_stdcell": (
        "sg13cmos5l_lgcp_1",
        "sg13cmos5l_sighold",
        "sg13cmos5l_slgcp_1",
        "sg13cmos5l_sdfbbp_1",
        "sg13cmos5l_dfrbp_2",
    ),
}

#: Characters a ``constraints.dont_use`` entry may contain: Liberty cell-name
#: characters (``[A-Za-z0-9_]``) plus the glob metacharacters ``abc -dont_use``
#: itself documents ("supports simple glob patterns in the cell name") and the
#: punctuation real library cell names use. Deliberately an allowlist, not a
#: blocklist: each entry is interpolated verbatim into a generated ``.ys``
#: script's own ``abc`` line, so an entry containing whitespace or a command
#: separator would silently corrupt that line into a different Yosys command
#: rather than being rejected.
DONT_USE_PATTERN_RE = re.compile(r"^[A-Za-z0-9_.*?!\[\]-]+$")


def _parse_liberty_or_none(liberty_path: str) -> Group | None:
    """The parsed liberty at ``liberty_path``, or ``None`` when it cannot be
    read or parsed (unreadable, invalid UTF-8, malformed)."""
    try:
        with open(liberty_path, encoding="utf-8") as handle:
            liberty_text = handle.read()
        return parse_liberty_text(liberty_text, source=liberty_path)
    except (OSError, UnicodeDecodeError, LibertyParseError):
        return None


def _cell_names(library: Group) -> frozenset[str]:
    return frozenset(cell.args[0] for cell in library.children("cell") if cell.args)


def liberty_cell_names(liberty_path: str) -> frozenset[str] | None:
    """Read Liberty cell names, returning None when none can be established."""
    library = _parse_liberty_or_none(liberty_path)
    if library is None:
        return None
    return _cell_names(library) or None


#: A pin name inside a Liberty boolean expression -- the identifier characters
#: ``synthesize``'s ``_LATCH_MAP_NAME`` lets a request's own pin names use.
_LATCH_ENABLE_PIN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")

#: Latch polarities ``request.latch_map`` may map, to the Yosys internal
#: primitive each one rewrites (issue #4458). ``$_DLATCH_N_`` is transparent
#: while its enable is low, ``$_DLATCH_P_`` while high.
LATCH_MAP_POLARITIES = {"positive": "$_DLATCH_P_", "negative": "$_DLATCH_N_"}

#: The single-control latch keys ``request.latch_map`` may map (issue
#: #11072), in rule-file order: key -> ``(enable polarity, control kind)``.
#: The prefix is the enable polarity, as on the plain keys; the kind says
#: what the control forces ``q`` to -- ``reset`` to 0 (``$_DLATCH_??0_``),
#: ``set`` to 1 (``$_DLATCH_??1_``). One key covers both polarities of the
#: primitive's ``R`` port: the active level of the library cell's control is
#: read from its Liberty ``clear``/``preset`` and the rule inverts ``R`` where
#: the two differ, so no key or flag states it.
LATCH_MAP_CONTROL_KEYS = {
    "positive_reset": ("positive", "reset"),
    "negative_reset": ("negative", "reset"),
    "positive_set": ("positive", "set"),
    "negative_set": ("negative", "set"),
}

#: Every ``latch_map`` key -> the entry keys that name a cell pin, in the
#: order the pin checks report them: ``enable``, ``data`` and ``q`` for every
#: key, plus the control pin (``reset`` or ``set``) a single-control entry
#: names. ``synthesize``'s ``_resolve_latch_map`` validates each entry's
#: shape against its row.
LATCH_MAP_PIN_KEYS = {
    **{key: ("enable", "data", "q") for key in LATCH_MAP_POLARITIES},
    **{
        key: ("enable", "data", "q", kind)
        for key, (_, kind) in LATCH_MAP_CONTROL_KEYS.items()
    },
}

#: Each ``latch_map`` polarity -> the enable level its ``$_DLATCH_*_`` is
#: transparent at, and so the level a mapped cell's Liberty ``latch`` ``enable``
#: must be active at -- unless the entry sets ``invert_enable`` (issue #9411),
#: when the generated techmap inverts the enable and the cell must instead be
#: transparent at the other level.
_LATCH_POLARITY_LEVELS = {"positive": "high", "negative": "low"}
_LATCH_OPPOSITE_POLARITY = {"positive": "negative", "negative": "positive"}


def latch_map_enable_polarity(key: str) -> str:
    """The enable polarity a ``latch_map`` key's primitive is transparent at:
    the key itself for ``positive``/``negative``, its prefix for a
    single-control key (issue #11072, :data:`LATCH_MAP_CONTROL_KEYS`)."""
    return LATCH_MAP_CONTROL_KEYS.get(key, (key,))[0]


def latch_map_sibling_key(key: str) -> str:
    """The ``latch_map`` key of the other enable polarity and the same
    control (``negative_reset`` for ``positive_reset``): where a cell refused
    under ``key`` for its enable polarity belongs."""
    polarity, _, kind = key.partition("_")
    return _LATCH_OPPOSITE_POLARITY[polarity] + (f"_{kind}" if kind else "")


def latch_enable_polarity(expression: str) -> str | None:
    """The polarity a Liberty ``latch`` group's ``enable`` expression declares
    (issue #9215): ``"positive"`` for a bare pin -- the latch is transparent
    while that pin is high (sky130 ``dlxtp``, gf180 ``latq``: ``"GATE"``,
    ``"E"``) -- and ``"negative"`` for ``!pin`` or ``pin'`` (sky130 ``dlxtn``:
    ``"!GATE_N"``). Anything else -- no expression, a compound one such as
    ``"E&EN"``, or one that does not reduce to a single pin -- is ``None``:
    a polarity this reader must not guess."""
    pin = _single_pin(expression)
    return None if pin is None else pin[1]


def latch_data_pin(expression: str) -> str | None:
    """The one pin a Liberty ``latch`` group's ``data_in`` expression names
    (issue #9245), read by the same single-pin recognition as the enable:
    ``"D"`` for ``"D"``, ``"(D)"``, ``"!D"`` and gf180mcu's ``"(!D)"`` (the
    inversion is the state variable's -- its ``Q`` is ``IQN1`` -- not the
    pin's). ``None`` for no expression or a compound one such as ``"D|DL"``,
    a pin this reader must not guess."""
    pin = _single_pin(expression)
    return None if pin is None else pin[0]


def _single_pin(expression: str) -> tuple[str, str] | None:
    """The ``(pin, polarity)`` a Liberty expression reduces to when it names
    one pin: ``("E", "positive")`` for a bare pin and ``("E", "negative")``
    for ``!E``, ``E'`` and either wrapped in parentheses that span the whole
    expression (``(!E)``). ``None`` for anything else: no expression, a
    compound one such as ``"E&EN"``, or one that does not reduce to a
    single pin."""
    text = expression.strip()
    while text.startswith("(") and text.endswith(")") and _paren_wraps_whole(text):
        text = text[1:-1].strip()
    if _LATCH_ENABLE_PIN_RE.fullmatch(text):
        return text, "positive"
    if text.startswith("!"):
        inverted = text[1:].strip()
    elif text.endswith("'"):
        inverted = text[:-1].strip()
    else:
        return None
    if _LATCH_ENABLE_PIN_RE.fullmatch(inverted):
        return inverted, "negative"
    return None


def _paren_wraps_whole(text: str) -> bool:
    """Whether ``text``'s leading ``(`` is matched by its final ``)`` -- i.e.
    the pair wraps the whole expression (``(!E)``) rather than closing early
    on a sub-expression (``(E)&(F)``)."""
    depth = 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index == len(text) - 1
    return False


def latch_polarities(library: Group) -> dict[str, str]:
    """Cell name -> ``"positive"``/``"negative"`` for every cell whose ``latch``
    group's ``enable`` :func:`latch_enable_polarity` can read. A cell with no
    ``latch`` group, no ``enable``, an unreadable one, or several latch groups
    that disagree is absent."""
    seen: dict[str, set[str]] = {}
    for cell in library.children("cell"):
        if not cell.args:
            continue
        for latch in cell.children("latch"):
            polarity = latch_enable_polarity(latch.attributes.get("enable", ""))
            if polarity is not None:
                seen.setdefault(cell.args[0], set()).add(polarity)
    return {
        name: next(iter(polarities))
        for name, polarities in seen.items()
        if len(polarities) == 1
    }


def liberty_latch_polarities(liberty_path: str) -> dict[str, str] | None:
    """:func:`latch_polarities` of the liberty at ``liberty_path``; ``None``
    when the file cannot be read or parsed."""
    library = _parse_liberty_or_none(liberty_path)
    return None if library is None else latch_polarities(library)


def _cell_groups(library: Group, cell: str) -> list[Group]:
    return [
        group
        for group in library.children("cell")
        if group.args and group.args[0] == cell
    ]


def _cell_pin_directions(library: Group, cell: str) -> dict[str, str]:
    """Pin name -> the ``direction`` its ``pin`` group declares (lower-cased,
    empty when none is declared), in Liberty order: the cell's scalar pin
    interface -- bus pins are ``bus`` groups, which no ``latch_map`` name can
    spell. Empty when the liberty gives the cell no ``pin`` group."""
    directions: dict[str, str] = {}
    for group in _cell_groups(library, cell):
        for pin in group.children("pin"):
            if pin.args:
                direction = pin.attributes.get("direction", "")
                directions.setdefault(pin.args[0], direction.strip().lower())
    return directions


def latch_role_pins(library: Group, cell: str) -> tuple[str | None, str | None]:
    """``(enable, data)``: the one pin each role's expression names across the
    cell's ``latch`` groups (issue #9245) -- ``enable`` by the recognition
    behind :func:`latch_enable_polarity`, ``data_in`` by
    :func:`latch_data_pin` -- or ``None`` for a role that names no single
    pin: no ``latch`` group, a compound expression, or several groups that
    disagree."""
    enables: set[str] = set()
    datas: set[str] = set()
    for group in _cell_groups(library, cell):
        for latch in group.children("latch"):
            enable = _single_pin(latch.attributes.get("enable", ""))
            if enable is not None:
                enables.add(enable[0])
            data = latch_data_pin(latch.attributes.get("data_in", ""))
            if data is not None:
                datas.add(data)
    return (
        next(iter(enables)) if len(enables) == 1 else None,
        next(iter(datas)) if len(datas) == 1 else None,
    )


def latch_map_liberty_error(
    latch_map: dict[str, dict[str, Any]], liberty_path: str
) -> str | None:
    """The message refusing the first ``latch_map`` entry the resolved liberty
    rejects, or ``None`` when every entry is acceptable or the liberty cannot
    be read: a ``cell`` the liberty does not define (issue #4458), a latch
    of the wrong polarity (issue #9215), or a pin the cell does not have or
    does not use in that role (issue #9245, :func:`_latch_map_pin_error`).
    Without ``invert_enable``, ``latch_map`` substitutes pins without
    inverting the enable, so a ``negative`` entry onto an active-high latch
    would report ``latches: 0`` with the latch transparent on the opposite
    phase: the cell's polarity must equal the key's. With ``invert_enable``
    (issue #9411) the generated techmap inserts a ``$_NOT_`` on the enable,
    so the cell's polarity must be the *opposite* of the key's instead. A
    polarity the liberty does not declare is not checked either way.

    A single-control key (issue #11072) gets the same checks under its own
    name, its enable polarity read by :func:`latch_map_enable_polarity`; the
    control pin is checked by :mod:`klayout_tools.synthesize_latch_map`."""
    library = _parse_liberty_or_none(liberty_path)
    if library is None:
        return None
    names = _cell_names(library)
    polarities = latch_polarities(library)
    basename = os.path.basename(liberty_path)
    for key, entry in latch_map.items():
        cell = entry["cell"]
        if cell not in names:
            return (
                f"request.latch_map.{key}.cell '{cell}' is not a cell in "
                f"the resolved liberty '{basename}'"
            )
        polarity = latch_map_enable_polarity(key)
        cell_polarity = polarities.get(cell)
        invert_enable = entry.get("invert_enable") is True
        needed_polarity = (
            _LATCH_OPPOSITE_POLARITY[polarity] if invert_enable else polarity
        )
        if cell_polarity is not None and cell_polarity != needed_polarity:
            where = f"request.latch_map.{key}"
            cell_level = _LATCH_POLARITY_LEVELS[cell_polarity]
            cell_facts = (
                f"{where}.cell '{cell}' is an active-{cell_level}-enable latch "
                f"in the resolved liberty '{basename}' (transparent while its "
                f"enable is {cell_level})"
            )
            if invert_enable:
                needed_level = _LATCH_POLARITY_LEVELS[needed_polarity]
                return (
                    f"{cell_facts}, but '{key}' with "
                    f"invert_enable: true needs a latch transparent while its "
                    f"enable is {needed_level}, because the inserted inverter "
                    f"flips the enable; set {where}.invert_enable to false to "
                    f"map this cell as-is, or name an active-{needed_level}-enable "
                    "latch"
                )
            entry_level = _LATCH_POLARITY_LEVELS[polarity]
            return (
                f"{cell_facts}, but '{key}' maps a latch "
                f"transparent while its enable is {entry_level}; latch_map "
                f"substitutes pins without inverting the enable unless "
                f"invert_enable is true, so set {where}.invert_enable to true "
                f"to insert a library inverter on the enable, map this cell "
                f"under '{latch_map_sibling_key(key)}', or name an "
                f"active-{entry_level}-enable latch"
            )
        problem = _latch_map_pin_error(key, entry, library, basename)
        if problem is not None:
            return problem
    return None


def _latch_map_pin_error(
    key: str, entry: dict[str, Any], library: Group, basename: str
) -> str | None:
    """The message refusing ``entry``'s pin names or roles (issue #9245), or
    ``None``. Where the liberty declares the cell's pins: every pin the entry
    names -- :data:`LATCH_MAP_PIN_KEYS`' row for its key -- must be one of
    them; its ``enable`` and ``data`` must be the pins the cell's ``latch``
    group names for those roles, where it names a single pin for the role;
    and its ``q`` must have direction ``output``, where its ``pin`` group
    declares a direction. A liberty that says nothing about a pin or a role
    -- a cell with no ``pin`` group, a compound ``enable`` or ``data_in``, a
    pin with no ``direction`` -- leaves that check out: the request author
    owns what the liberty does not."""
    directions = _cell_pin_directions(library, entry["cell"])
    if not directions:
        return None
    where = f"request.latch_map.{key}"
    cell = f"cell '{entry['cell']}' in the resolved liberty '{basename}'"
    for pin_key in LATCH_MAP_PIN_KEYS[key]:
        if entry[pin_key] not in directions:
            return (
                f"{where}.{pin_key} '{entry[pin_key]}' is not a pin of {cell} "
                f"(its pins are {', '.join(directions)})"
            )
    enable_pin, data_pin = latch_role_pins(library, entry["cell"])
    for key, expected, attribute in (
        ("enable", enable_pin, "enable"),
        ("data", data_pin, "data_in"),
    ):
        if expected is not None and entry[key] != expected:
            return (
                f"{where}.{key} '{entry[key]}' is not the {key} pin of {cell} "
                f"(its latch {attribute} is '{expected}'); latch_map.{key} must "
                "name that pin"
            )
    direction = directions[entry["q"]]
    if direction and direction != "output":
        return (
            f"{where}.q '{entry['q']}' has direction '{direction}' in {cell}; "
            "latch_map.q must name an output pin (expected direction 'output')"
        )
    return None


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


def latch_map_techmap_text(latch_map: dict[str, dict[str, Any]]) -> str:
    """The Yosys ``techmap`` rule file for ``latch_map`` (issue #4458): one
    module per mapped polarity, instantiating the library latch in place of
    the ``$_DLATCH_*_`` primitive (ports ``E``/``D``/``Q``), its enable
    wired by :func:`_enable_wiring`. Only the plain ``positive``/``negative``
    keys are written here, and a map using only those yields the pre-#11072
    text byte for byte; the single-control keys' rules follow it
    (:mod:`klayout_tools.synthesize_latch_map`)."""
    chunks = ["// Generated by klt synthesize from request.latch_map (issue #4458)\n"]
    for polarity, primitive in LATCH_MAP_POLARITIES.items():
        entry = latch_map.get(polarity)
        if entry is None:
            continue
        lines = [f"module \\{primitive} (input E, input D, output Q);"]
        wiring, enable = _enable_wiring(polarity, entry)
        lines += wiring
        lines += [
            f"  {entry['cell']} _TECHMAP_REPLACE_ ({enable}, "
            f".{entry['data']}(D), .{entry['q']}(Q));",
            "endmodule",
        ]
        chunks.append("\n".join(lines) + "\n")
    return "\n".join(chunks)


def resolve_dont_use_globs(
    library_defaults: tuple[str, ...], requested: tuple[str, ...], mode: str
) -> tuple[str, ...]:
    """Combine library and request patterns according to the validated mode."""
    if mode == "none":
        return ()
    if mode == "replace":
        return requested
    return tuple(dict.fromkeys((*library_defaults, *requested)))


def first_matching_glob(cell: str, globs: tuple[str, ...]) -> str | None:
    """Return the first exclusion pattern that matches the case-sensitive cell name."""
    return next((pattern for pattern in globs if fnmatchcase(cell, pattern)), None)

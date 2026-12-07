"""Resolve standard-cell exclusions for synthesis and place-and-route, and
check a ``latch_map`` against the latch polarity a Liberty declares
(issue #9215)."""

import os
import re
from fnmatch import fnmatchcase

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

#: Each ``latch_map`` polarity -> the enable level its ``$_DLATCH_*_`` is
#: transparent at, and so the level a mapped cell's Liberty ``latch`` ``enable``
#: must be active at.
_LATCH_POLARITY_LEVELS = {"positive": "high", "negative": "low"}


def latch_enable_polarity(expression: str) -> str | None:
    """The polarity a Liberty ``latch`` group's ``enable`` expression declares
    (issue #9215): ``"positive"`` for a bare pin -- the latch is transparent
    while that pin is high (sky130 ``dlxtp``, gf180 ``latq``: ``"GATE"``,
    ``"E"``) -- and ``"negative"`` for ``!pin`` or ``pin'`` (sky130 ``dlxtn``:
    ``"!GATE_N"``). Anything else -- no expression, a compound one such as
    ``"E&EN"``, or one that does not reduce to a single pin -- is ``None``:
    a polarity this reader must not guess."""
    text = expression.strip()
    while text.startswith("(") and text.endswith(")") and _paren_wraps_whole(text):
        text = text[1:-1].strip()
    if _LATCH_ENABLE_PIN_RE.fullmatch(text):
        return "positive"
    if text.startswith("!") and _LATCH_ENABLE_PIN_RE.fullmatch(text[1:].strip()):
        return "negative"
    if text.endswith("'") and _LATCH_ENABLE_PIN_RE.fullmatch(text[:-1].strip()):
        return "negative"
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


def latch_map_liberty_error(
    latch_map: dict[str, dict[str, str]], liberty_path: str
) -> str | None:
    """The message refusing the first ``latch_map`` entry the resolved liberty
    rejects, or ``None`` when every entry is acceptable or the liberty cannot
    be read: a ``cell`` the liberty does not define (issue #4458), or a latch
    of the other polarity (issue #9215). ``latch_map`` substitutes pins
    without inverting the enable, so a ``negative`` entry onto an active-high
    latch would report ``latches: 0`` with the latch transparent on the
    opposite phase; a polarity the liberty does not declare is not checked."""
    library = _parse_liberty_or_none(liberty_path)
    if library is None:
        return None
    names = _cell_names(library)
    polarities = latch_polarities(library)
    basename = os.path.basename(liberty_path)
    for polarity, entry in latch_map.items():
        cell = entry["cell"]
        if cell not in names:
            return (
                f"request.latch_map.{polarity}.cell '{cell}' is not a cell in "
                f"the resolved liberty '{basename}'"
            )
        cell_polarity = polarities.get(cell)
        if cell_polarity is not None and cell_polarity != polarity:
            cell_level = _LATCH_POLARITY_LEVELS[cell_polarity]
            entry_level = _LATCH_POLARITY_LEVELS[polarity]
            return (
                f"request.latch_map.{polarity}.cell '{cell}' is an "
                f"active-{cell_level}-enable latch in the resolved liberty "
                f"'{basename}' (transparent while its enable is {cell_level}), "
                f"but '{polarity}' maps a latch transparent while its enable "
                f"is {entry_level}; latch_map substitutes pins without "
                "inverting the enable, so map this cell under "
                f"'{cell_polarity}' or name an active-{entry_level}-enable "
                "latch"
            )
    return None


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

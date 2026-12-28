"""``abc -genlib`` mapping for a Liberty ABC's own reader cannot map (issue #11667).

ABC's ``read_lib`` refuses a library with fewer than three cell classes
(``Library with only 2 cell classes cannot be used.``), and its ``&nf``
mapper crashes -- ``ERROR: ABC failed with status 8B`` -- on a three-class
library with no buffer, so a small or in-progress standard-cell library
cannot be mapped with ``abc -liberty`` at all. Yosys's ``abc -genlib <file>``
takes a SIS-style gate library instead. ``request.synthesis.abc_genlib`` makes
``klt synthesize`` generate one from the resolved Liberty's own ``area`` and
pin ``function`` attributes, so the mapping targets are exactly the Liberty's
cells. ``dfflibmap`` and ``stat`` keep reading the Liberty unchanged.

A genlib carries no timing arcs, so on this path ``abc`` gets no ``-constr``,
``-D`` or ``-dont_use`` (``help abc``: ``-dont_use`` is "only supported with
Liberty cell libraries", and ABC ignores it silently otherwise -- verified
live on 0.67). Exclusions are applied by leaving the matching cells out of the
generated genlib instead; ``timing`` is ``null`` and the response says so.

ABC's mapper needs a buffer and constant gates in the library to build its
choices, and crashes rather than refuses without them (verified live: INV +
NAND2 plus buffer, or plus either constant, each crash; plus all three maps
to INV and NAND2 only). The generated genlib therefore always appends three
*placeholder* gates at a prohibitive area. A placeholder in the mapped
netlist means the Liberty has no cell for that function and the netlist is
not implementable: :func:`check_placeholders` fails the run naming it.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import hashlib
import math
import os
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from . import env_provenance, synthesize_abc
from .liberty_parse import Group, LibertyParseError, parse_liberty
from .synthesize_abc_stages import SynthesizeError

#: The three gates ABC's mapper needs and a small library may lack (module
#: docstring). Named so a reader of the netlist sees they are not library
#: cells; :func:`placeholder_cells` matches exactly these names.
PLACEHOLDER_BUF = "klt_abc_buf"
PLACEHOLDER_CONST0 = "klt_abc_const0"
PLACEHOLDER_CONST1 = "klt_abc_const1"
PLACEHOLDER_GATES: tuple[str, ...] = (
    PLACEHOLDER_BUF,
    PLACEHOLDER_CONST0,
    PLACEHOLDER_CONST1,
)

#: Area given to every placeholder gate: large enough that ABC never prefers
#: one while any Liberty cell can implement the node (the smallest real
#: Liberty area is far below it), so a placeholder reaches the netlist only
#: when nothing else can.
_PLACEHOLDER_AREA = 1000000

#: The one ``PIN`` line every non-constant gate carries: ``*`` is the genlib
#: wildcard for "every input pin", so one line covers a gate of any fan-in.
#: Phase ``UNKNOWN``, unit load, and a unit block delay per transition -- the
#: same shape the sg13g2 flow's own ``cells.genlib`` uses, which keeps
#: ``&nf``'s area-delay choices meaningful without claiming Liberty timing.
_PIN_LINE = "PIN * UNKNOWN 1 999 1 0 1 0"

#: A Verilog identifier: the only pin-name shape a genlib formula can spell.
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TOKEN_RE = re.compile(r"\s*('|!|~|&|\*|\+|\||\^|\(|\)|0|1|[A-Za-z_][A-Za-z0-9_]*)")

#: ``warnings.by_category`` key of the genlib path's skipped-capability
#: disclosure (module docstring).
GENLIB_WARNING_CATEGORY = "abc_genlib"

# --------------------------------------------------------------------------- #
# Liberty function -> genlib formula
# --------------------------------------------------------------------------- #

# A parsed Liberty ``function``: ``("pin", name)``, ``("const", bool)``,
# ``("!", operand)`` or ``(op, operands)`` with ``op`` one of ``* + ^``.
_Node = tuple[Any, Any]


def genlib_formula(function: str, inputs: Collection[str]) -> str | None:
    """The genlib formula for Liberty pin ``function`` over ``inputs``, or
    ``None`` when it cannot be expressed: a name the cell does not declare as
    an input, a constant nested inside a larger expression (genlib's
    ``CONST0``/``CONST1`` are whole-gate functions only), an input the
    function never references (the gate would have fewer pins than the
    cell), or syntax this reader does not know (bus bit-selects,
    juxtaposition-as-AND).

    Liberty's ``'`` (postfix NOT) becomes genlib's prefix ``!``, ``&``/``*``
    become ``*``, ``+``/``|`` become ``+``, ``^`` stays ``^``. Every
    compound operand is parenthesised, so no precedence is relied on.
    """
    tree = _parse_function(function, inputs)
    if tree is None or _nested_const(tree) or _pins(tree) != frozenset(inputs):
        return None
    return _emit(tree)


def _parse_function(function: str, inputs: Collection[str]) -> _Node | None:
    tokens: list[str] = []
    position = 0
    while position < len(function):
        if function[position].isspace():
            position += 1
            continue
        match = _TOKEN_RE.match(function, position)
        if match is None:
            return None
        tokens.append(match.group(1))
        position = match.end()
    tree, end = _parse_or(tokens, 0, inputs)
    return tree if tree is not None and end == len(tokens) else None


def _parse_or(
    tokens: list[str], position: int, inputs: Collection[str]
) -> tuple[_Node | None, int]:
    return _chain(_parse_xor, ("+", "|"), "+", tokens, position, inputs)


def _parse_xor(
    tokens: list[str], position: int, inputs: Collection[str]
) -> tuple[_Node | None, int]:
    return _chain(_parse_and, ("^",), "^", tokens, position, inputs)


def _parse_and(
    tokens: list[str], position: int, inputs: Collection[str]
) -> tuple[_Node | None, int]:
    return _chain(_parse_unary, ("&", "*"), "*", tokens, position, inputs)


def _chain(
    operand: Callable[[list[str], int, Collection[str]], tuple[_Node | None, int]],
    operators: tuple[str, ...],
    op: str,
    tokens: list[str],
    position: int,
    inputs: Collection[str],
) -> tuple[_Node | None, int]:
    """``operand (op operand)*`` at one precedence level; the operand parser
    is the next tighter level, :func:`_parse_unary` at the bottom."""
    node, position = operand(tokens, position, inputs)
    if node is None:
        return None, position
    operands = [node]
    while _peek(tokens, position) in operators:
        position += 1
        node, position = operand(tokens, position, inputs)
        if node is None:
            return None, position
        operands.append(node)
    return (operands[0] if len(operands) == 1 else (op, tuple(operands))), position


def _peek(tokens: list[str], position: int) -> str | None:
    return tokens[position] if position < len(tokens) else None


def _parse_unary(
    tokens: list[str], position: int, inputs: Collection[str]
) -> tuple[_Node | None, int]:
    if _peek(tokens, position) in ("!", "~"):
        operand, position = _parse_unary(tokens, position + 1, inputs)
        return (None, position) if operand is None else (("!", operand), position)
    node, position = _parse_primary(tokens, position, inputs)
    while node is not None and _peek(tokens, position) == "'":
        node, position = ("!", node), position + 1
    return node, position


def _parse_primary(
    tokens: list[str], position: int, inputs: Collection[str]
) -> tuple[_Node | None, int]:
    token = _peek(tokens, position)
    if token == "(":
        node, position = _parse_or(tokens, position + 1, inputs)
        if node is None or _peek(tokens, position) != ")":
            return None, position
        return node, position + 1
    if token in ("0", "1"):
        return ("const", token == "1"), position + 1
    if token is not None and _IDENTIFIER_RE.fullmatch(token) and token in inputs:
        return ("pin", token), position + 1
    return None, position


def _pins(node: _Node) -> frozenset[str]:
    kind, value = node
    if kind == "pin":
        return frozenset({value})
    if kind == "const":
        return frozenset()
    operands = (value,) if kind == "!" else value
    return frozenset().union(*(_pins(operand) for operand in operands))


def _nested_const(node: _Node) -> bool:
    """Whether a constant appears anywhere below the root (genlib's
    ``CONST0``/``CONST1`` are whole-gate functions only)."""
    kind, value = node
    if kind in ("pin", "const"):
        return False
    operands = (value,) if kind == "!" else value
    return any(operand[0] == "const" or _nested_const(operand) for operand in operands)


def _emit(node: _Node) -> str:
    kind, value = node
    if kind == "pin":
        return value
    if kind == "const":
        return "CONST1" if value else "CONST0"
    if kind == "!":
        return f"!({_emit(value)})"
    return "(" + kind.join(_emit(operand) for operand in value) + ")"


# --------------------------------------------------------------------------- #
# Liberty -> genlib
# --------------------------------------------------------------------------- #


def _usable_area(cell: Group) -> float | None:
    raw = cell.attributes.get("area")
    if raw is None:
        return None
    try:
        area = float(raw)
    except ValueError:
        return None
    return area if math.isfinite(area) and area > 0 else None


def _input_names(cell: Group) -> frozenset[str]:
    return frozenset(
        pin.args[0]
        for pin in cell.children("pin")
        if pin.args and pin.attributes.get("direction") == "input"
    )


def _functional_outputs(cell: Group) -> list[Group]:
    return [
        pin for pin in cell.children("pin") if pin.args and "function" in pin.attributes
    ]


def _area_text(area: float) -> str:
    """Liberty ``area`` as genlib reads it: up to ten significant digits,
    never exponent notation for a real cell area (``1e+06`` for the
    placeholder area included)."""
    return f"{area:.10g}"


def _classify(cell: Group, exclude: tuple[str, ...]) -> str | tuple[float, str]:
    """Why ``cell`` cannot be a genlib gate, or its ``(area, formula)``.

    A cell is a gate only when it is combinational (no ``ff``/``latch``
    group), has exactly one output pin carrying a ``function`` over every
    one of its input pins, and a finite positive ``area``.
    """
    name = cell.args[0]
    if name in PLACEHOLDER_GATES:
        return "placeholder_name"
    if _matching_glob(name, exclude) is not None:
        return "excluded"
    if cell.children("ff") or cell.children("latch"):
        return "sequential"
    outputs = _functional_outputs(cell)
    if len(outputs) != 1:
        return "no_single_output_function"
    area = _usable_area(cell)
    if area is None:
        return "no_usable_area"
    formula = genlib_formula(outputs[0].attributes["function"], _input_names(cell))
    return "unexpressible_function" if formula is None else (area, formula)


def _matching_glob(name: str, globs: tuple[str, ...]) -> str | None:
    for glob in globs:
        if fnmatch.fnmatchcase(name, glob):
            return glob
    return None


def genlib_text(
    liberty: Group, *, exclude: tuple[str, ...] = ()
) -> tuple[str, dict[str, Any]]:
    """``(text, report)`` for the genlib generated from parsed ``liberty``.

    ``report["cells"]`` names the Liberty cells that became gates, in Liberty
    order; ``report["skipped_cells"]`` maps every other cell to why it was
    left out (:func:`_classify` -- ``"excluded"`` for a cell matching an
    ``exclude`` glob, i.e. the run's ``dont_use`` list, which the genlib path
    applies by omission).
    """
    lines = [
        f"GATE {PLACEHOLDER_CONST0} {_area_text(_PLACEHOLDER_AREA)} Y=CONST0;",
        f"GATE {PLACEHOLDER_CONST1} {_area_text(_PLACEHOLDER_AREA)} Y=CONST1;",
        f"GATE {PLACEHOLDER_BUF} {_area_text(_PLACEHOLDER_AREA)} Y=A;",
        _PIN_LINE,
    ]
    cells: list[str] = []
    skipped: dict[str, str] = {}
    for cell in liberty.children("cell"):
        if not cell.args:
            continue
        verdict = _classify(cell, exclude)
        if isinstance(verdict, str):
            skipped[cell.args[0]] = verdict
            continue
        area, formula = verdict
        lines.append(f"GATE {cell.args[0]} {_area_text(area)} Y={formula};")
        if formula not in ("CONST0", "CONST1"):
            lines.append(_PIN_LINE)
        cells.append(cell.args[0])
    return "\n".join(lines) + "\n", {"cells": cells, "skipped_cells": skipped}


def write_genlib(
    liberty_path: str, genlib_path: str, *, exclude: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Write the genlib for ``liberty_path`` to ``genlib_path`` and return its
    disclosure: :func:`genlib_text`'s report plus ``sha256`` of the written
    text, ``placeholders`` and ``constraints_applied`` (always ``false`` --
    a genlib carries no delay information). A Liberty with no usable cell is
    an error naming the option: ABC would crash on an empty library.
    """
    try:
        liberty = parse_liberty(liberty_path)
    except LibertyParseError as exc:
        raise SynthesizeError(f"request.synthesis.abc_genlib: {exc}") from exc
    text, report = genlib_text(liberty, exclude=exclude)
    if not report["cells"]:
        raise SynthesizeError(
            "request.synthesis.abc_genlib: the liberty has no combinational cell "
            "with a usable area and function to map with"
        )
    try:
        with open(genlib_path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise SynthesizeError(f"could not write genlib '{genlib_path}': {exc}") from exc
    return {
        **report,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "placeholders": list(PLACEHOLDER_GATES),
        "constraints_applied": False,
    }


def placeholder_cells(counts: dict[str, int]) -> list[str]:
    """The placeholder gates present in a final ``num_cells_by_type``."""
    return sorted(cell for cell in PLACEHOLDER_GATES if counts.get(cell))


def check_placeholders(
    report: dict[str, Any] | None, counts: dict[str, Any], error_cls: type[Exception]
) -> None:
    """Fail a genlib run whose mapped netlist needs a placeholder gate: the
    Liberty has no cell for that function, so the netlist is not
    implementable. ``report`` is ``None`` on the ``-liberty`` path: no-op.
    """
    if report is None:
        return
    found = placeholder_cells(counts if isinstance(counts, dict) else {})
    if found:
        raise error_cls(
            "request.synthesis.abc_genlib left placeholder gate(s) in the "
            "netlist: " + ", ".join(found) + ". The liberty has no cell ABC "
            "could use for that function, so the netlist is not implementable."
        )


# --------------------------------------------------------------------------- #
# Run integration
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class MappingConstraints:
    """What the mapping stage's ``abc`` line gets (issue #11667).

    ``available`` is whether the ``-liberty`` path would have passed
    ``-constr`` (a request ``constraints.abc_constr`` or a built-in table
    entry); on the genlib path ``inputs``/``source``/``path``/``log_path``
    are all ``None`` and ``delay_target_ps`` is ``None`` too, so the response
    reports exactly what ``abc`` was given and never ABC timing as if the
    request's constraints had been applied.
    """

    inputs: tuple[str, float] | None
    source: str | None
    path: str | None
    log_path: str | None
    delay_target_ps: int | None
    available: bool


def stage_constraints(
    *,
    genlib: bool,
    requested: tuple[str, float] | None,
    builtin: tuple[str, float] | None,
    delay_target_ps: int | None,
    output_dir: str,
    hdl_toplevel: str,
    write_constr: Callable[[str, str, float], None],
) -> MappingConstraints:
    """The ``-constr`` staging :func:`run_synthesize` performs, reduced to
    nothing on the genlib path. Writes ``<top>_abc.constr`` exactly as before
    when a Liberty mapping has constraint inputs."""
    inputs = requested or builtin
    available = inputs is not None
    source = "request" if requested is not None else "builtin" if available else None
    if genlib:
        return MappingConstraints(None, None, None, None, None, available)
    path = log_path = None
    if inputs is not None:
        path = os.path.join(output_dir, f"{hdl_toplevel}_abc.constr")
        log_path = os.path.join(output_dir, f"{hdl_toplevel}_abc.log")
        write_constr(path, *inputs)
    return MappingConstraints(
        inputs, source, path, log_path, delay_target_ps, available
    )


def stage(
    mapping: synthesize_abc.AbcMapping,
    liberty_path: str,
    exclude: tuple[str, ...],
    output_dir: str,
    hdl_toplevel: str,
    repo_root: str | None,
) -> tuple[str | None, dict[str, Any] | None]:
    """``(path, disclosure)`` of the genlib this run maps through, or
    ``(None, None)`` on the ``-liberty`` path. The file is
    ``<top>_abc.genlib`` beside the script, so the generated ``.ys`` reads it
    from the run directory like every other run artifact; ``repo_root`` is
    the response's repository for its ``{path, scope}`` field."""
    if not mapping.genlib:
        return None, None
    path = os.path.join(output_dir, f"{hdl_toplevel}_abc.genlib")
    report = write_genlib(liberty_path, path, exclude=exclude)
    return path, {
        **report,
        "path": env_provenance.repo_relative_path(path, repo_root=repo_root),
    }


def with_report(
    mapping: synthesize_abc.AbcMapping | None, report: dict[str, Any] | None
) -> synthesize_abc.AbcMapping | None:
    """``mapping`` carrying the written genlib's ``report`` for the response."""
    if mapping is None or report is None:
        return mapping
    return dataclasses.replace(mapping, genlib_report=report)


def constraint_warning(report: dict[str, Any] | None) -> dict[str, str]:
    """The genlib path's capability disclosure (module docstring), or ``{}`
    on the ``-liberty`` path: one ``abc_genlib`` warning per genlib run,
    whatever the request asked for, because the path skips ABC constraints,
    the delay target and ABC timing for every request alike."""
    if report is None:
        return {}
    return {
        GENLIB_WARNING_CATEGORY: (
            "Mapped through a generated gate library (abc -genlib; "
            "request.synthesis.abc_genlib). A genlib carries no timing arcs, "
            "so ABC constraints, the clock_period_ns delay target, "
            "load-driven sizing/buffering and ABC timing were not applied "
            "(timing is null); the sta field still reports the native "
            "critical path against the liberty."
        )
    }

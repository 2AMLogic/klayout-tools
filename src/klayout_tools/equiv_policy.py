"""The comparison policy a ``klt equiv`` request can select (issue #11739):
``request.assume``, a condition on the inputs outside which the two sides are
not compared, and ``request.three_valued``, which compares an unknown (``x``)
output bit as a value of its own instead of solving it as ``0``.

This module reads and validates both fields, echoes them into the report and
compares that echo under ``--check``. It also owns the ``sat`` options for
unknown values, the bit rule a three-valued replay is judged by and the refusal
of the one construct that mode cannot model, a conditional ``z``. How an
assumption becomes part of the proof is :mod:`klayout_tools.equiv_assume`'s.
Both fields belong to the combinational ``"yosys"`` engine;
``"yosys-sequential"`` refuses them. ``equiv_gold_x`` imports it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .equiv_errors import EquivError

if TYPE_CHECKING:  # importing it here would close an import cycle
    from .equiv_source_guard import SourceFacts

ASSUME_FIELD = "assume"
THREE_VALUED_FIELD = "three_valued"
POLICY_ENGINE = "yosys"

#: The ``sat`` options that model unknown values and keep every input defined
#: (``0`` or ``1``): ``three_valued`` and ``ignore_gold_x`` (#11742) both need
#: them.
UNDEF_SAT_FLAGS = "-enable_undef -set-def-inputs "

#: The whole vocabulary of an assumption. It is request text that ends up in a
#: generated Verilog module, so it is read as these tokens and nothing else:
#: no ``;``, assignment, comment, attribute, string, escape, macro or ``$``
#: call can be spelled, and every name is later checked against gold's inputs.
#: Literals carry no ``x``/``z``/``?`` digit. ``[`` is read only to be refused
#: by name.
_TOKEN_RE = re.compile(
    r"""\s*(?:
    (?P<number>(?:(?:[0-9]+\s*)?'[sS]?
        (?:[bB]\s*[01][01_]*|[oO]\s*[0-7][0-7_]*
           |[dD]\s*[0-9][0-9_]*|[hH]\s*[0-9a-fA-F][0-9a-fA-F_]*)
      )|[0-9][0-9_]*)
    |(?P<name>[A-Za-z_][A-Za-z0-9_$]*)
    |(?P<op><<<|>>>|<<|>>|<=|>=|==|!=|&&|\|\||~&|~\||~\^|\^~
        |[!~&|^<>+\-?:()\[{},])
    )""",
    re.VERBOSE,
)
_CLOSERS = {")": "(", "}": "{"}


def tokenize_assumption(expression: str) -> list[tuple[str, str]]:
    """``expression`` as ``(kind, text)`` tokens, ``kind`` being ``"number"``,
    ``"name"`` or ``"op"``. Raises :class:`EquivError` for a character outside
    the vocabulary, a select or unbalanced brackets.

    Selects are refused because the elaborated design keeps a port only as a
    flat vector: on ``input [1:0][1:0] a`` the source's ``a[1]`` is two bits,
    not one. A whole port's value is the same either way."""
    where = f"request.{ASSUME_FIELD}"
    text = expression.rstrip()
    tokens: list[tuple[str, str]] = []
    open_brackets: list[str] = []
    position = 0
    while position < len(text):
        match = _TOKEN_RE.match(text, position)
        if match is None:
            rest = text[position:].lstrip()
            raise EquivError(f"{where} is malformed: unsupported syntax at {rest!r}")
        position = match.end()
        kind = str(match.lastgroup)
        token = match.group(kind)
        tokens.append((kind, token))
        if token == "[":
            raise EquivError(
                f"{where}: bit and part selects are not supported, because a "
                "port's packed dimensions are not known to the proof; mask the "
                'whole port instead, e.g. "(d & 3\'d1) != 0" for bit 0'
            )
        if token in ("(", "{"):
            open_brackets.append(token)
        elif token in _CLOSERS:
            if not open_brackets or open_brackets.pop() != _CLOSERS[token]:
                raise EquivError(f"{where} is malformed: unbalanced {token!r}")
    if not tokens or open_brackets:
        raise EquivError(f"{where} is malformed: empty or unbalanced expression")
    return tokens


def proc_lines(keep_x: bool) -> list[str]:
    """The script lines that lower processes. ``keep_x`` is for a proof that
    models unknowns, where ``proc`` must read them as simulation does:

    * ``-ifx``: an ``x`` condition takes ``else``, and an ``x`` selector
      reaches ``default`` -- otherwise removed as dead where the listed values
      cover every ``0``/``1`` pattern;
    * ``-norom``: a ``case`` stays muxes, not a ROM that
      :func:`access_diagnostics` would have to reject;
    * ``-noopt``: the closing ``opt_expr`` rewrites ``v & ~v`` to ``0`` even
      where ``v`` is ``x``. Only the logic behind a memory's initial contents
      is still folded, because Yosys requires it to be constant."""
    if not keep_x:
        return ["proc"]
    return ["proc -ifx -norom -noopt", "opt_expr -keepdc t:$meminit* %ci*"]


#: Added to the sequential-cell error of a proof that models unknowns, where
#: ``proc -ifx`` finds latches the default comparison does not.
X_LATCH_HINT = (
    f" Under {THREE_VALUED_FIELD!r} or 'ignore_gold_x', a case without a "
    "default is a latch even if it lists every 0/1 value, because it holds "
    "its previous value when the selector is x: add a default."
)


@dataclass(frozen=True)
class ComparisonPolicy:
    """What the request selected; the defaults are the plain comparison."""

    assume: str | None = None
    three_valued: bool = False

    def echo(self) -> dict[str, Any]:
        """The report keys: only the fields the request turned on, so any
        other report keeps its shape."""
        echo: dict[str, Any] = {}
        if self.assume is not None:
            echo[ASSUME_FIELD] = self.assume
        if self.three_valued:
            echo[THREE_VALUED_FIELD] = True
        return echo


def resolve_policy(request_doc: dict[str, Any], engine: str) -> ComparisonPolicy:
    """Read ``request.assume`` / ``request.three_valued``. A field that cannot
    be applied -- wrong type, explicit ``null``, unreadable syntax, or an
    engine that does not implement it -- is an :class:`EquivError` naming it,
    never dropped."""
    assume = None
    if ASSUME_FIELD in request_doc:
        assume = request_doc[ASSUME_FIELD]
        if not isinstance(assume, str):
            raise EquivError(
                f"request.{ASSUME_FIELD} must be a string holding a Verilog "
                "expression over gold's inputs"
            )
        tokenize_assumption(assume)
    three_valued = request_doc.get(THREE_VALUED_FIELD, False)
    if not isinstance(three_valued, bool):
        raise EquivError(f"request.{THREE_VALUED_FIELD} must be true or false")
    policy = ComparisonPolicy(assume, three_valued)
    if engine != POLICY_ENGINE:
        for field in policy.echo():
            raise EquivError(
                f"request.{field} is only supported by the {POLICY_ENGINE!r} "
                f"engine, not {engine!r}"
            )
    return policy


def differing_outside_shared_x(
    names: list[str],
    gold: dict[str, str],
    gate: dict[str, str],
    counterexample: dict[str, Any],
) -> list[str]:
    """The ``names`` whose replayed bits differ somewhere the solver's model
    does not hold ``x`` on both sides. The three-valued proof calls those bits
    equal, but a replay can still read them apart: an undriven one is ``z``
    to Icarus."""

    def _differs(name: str) -> bool:
        solver = [
            counterexample[f"{side}_outputs"].get(name, {}).get("bin", "")
            for side in ("gold", "gate")
        ]
        bits = [gold[name], gate[name], *solver]
        if len({len(value) for value in bits}) != 1:
            return True
        return any(
            left != right and not model_left == model_right == "x"
            for left, right, model_left, model_right in zip(*bits, strict=True)
        )

    return [name for name in names if _differs(name)]


#: The net holding the bit index of a write such as ``y[i] = d`` whose ``i`` is
#: not a constant, as Yosys names it (``flatten`` prefixes the instance).
_WRITE_INDEX_NET = "$0$bitselwrite$pos$"

_UNMODELLED_ACCESS = {
    "memory_read_unsupported": "a memory read whose address can be x or out of "
    "range (only an address wired to inputs or constants, always in range, is "
    "known not to)",
    "variable_write_unsupported": "a write through a bit index that can be x "
    "(only an index wired to inputs or constants is known not to)",
    "casex_unsupported": "casex, where an x selector matches several arms and "
    "the first one wins (write it as casez or if/else)",
    "casez_undriven_unsupported": "casez in a design with an undriven net or a "
    "z inside logic, which casez treats as a wildcard in simulation",
    "two_state_unsupported": "a two-state type such as bit or int, which turns x "
    "into 0 in simulation only (use logic or integer)",
}


def _unmodelled_accesses(module: dict[str, Any], narrow_signed: bool) -> set[str]:
    """The :data:`_UNMODELLED_ACCESS` codes ``module`` earns. Only a signal
    wired to input bits and constants is known to be defined. With
    ``narrow_signed`` an address is known not to be negative only where its
    top bit is a constant ``0``."""
    inputs = {
        bit
        for port in module["ports"].values()
        if port["direction"] == "input"
        for bit in port["bits"]
    }
    defined = inputs | {"0", "1"}
    found = {
        "variable_write_unsupported"
        for name, net in module.get("netnames", {}).items()
        if _WRITE_INDEX_NET in name and not defined.issuperset(net["bits"])
    }
    for cell in module.get("cells", {}).values():
        kind = cell["type"]
        if not kind.startswith("$mem") or kind.startswith("$meminit"):
            continue
        if not kind.startswith("$memrd"):
            found.add("memory_read_unsupported")
            continue
        memory = module["memories"][cell["parameters"]["MEMID"].lstrip("\\")]
        address = cell["connections"]["ADDR"]
        low = sum(1 << i for i, bit in enumerate(address) if bit == "1")
        high = low + sum(1 << i for i, bit in enumerate(address) if bit in inputs)
        first = memory["start_offset"]
        if (
            not defined.issuperset(address)
            or (narrow_signed and address[-1] != "0")
            or low < first
            or high >= first + memory["size"]
        ):
            found.add("memory_read_unsupported")
    return found


def _reads_undriven(module: dict[str, Any]) -> bool:
    """Whether some cell or output of ``module`` reads a bit nothing drives."""
    ports = module["ports"].values()
    driven = {b for p in ports if p["direction"] == "input" for b in p["bits"]}
    read = {b for p in ports if p["direction"] != "input" for b in p["bits"]}
    for cell in module.get("cells", {}).values():
        for name, bits in cell["connections"].items():
            used = driven if cell["port_directions"][name] == "output" else read
            used.update(bits)
    return any(isinstance(bit, int) for bit in read - driven)


def _feeds_z(module: dict[str, Any]) -> bool:
    """Whether some cell of ``module`` is connected to a ``z`` constant."""
    return any(
        "z" in bits
        for cell in module.get("cells", {}).values()
        for bits in cell.get("connections", {}).values()
    )


def access_diagnostics(
    json_paths: list[str], facts: SourceFacts
) -> list[dict[str, str]]:
    """Why a proof that models unknowns cannot stand for an indexed access.
    ``json_paths`` dump each flattened side as elaborated. ``memory_map`` turns
    a memory read into muxes, where an out-of-range address picks a stored word
    and an ``x`` address the word both branches agree on; simulation reads
    ``x``. A write through an ``x`` bit index is lowered to shifts that make
    the whole vector ``x``; simulation writes nothing. ``facts`` are what the
    netlists no longer show (:mod:`klayout_tools.equiv_source_guard`)."""
    try:
        found: set[str] = set()
        for path in json_paths:
            with open(path, encoding="utf-8") as handle:
                modules = json.load(handle)["modules"]
            for module in modules.values():
                found |= _unmodelled_accesses(module, facts.narrow_signed)
                if facts.casez and (_reads_undriven(module) or _feeds_z(module)):
                    found.add("casez_undriven_unsupported")
    except (OSError, ValueError, KeyError) as exc:
        raise EquivError(f"could not read the designs yosys wrote: {exc}") from exc
    if facts.casex:
        found.add("casex_unsupported")
    if facts.two_state:
        found.add("two_state_unsupported")
    return [
        {
            "severity": "error",
            "code": code,
            "message": f"request.{THREE_VALUED_FIELD} and request.ignore_gold_x "
            f"cannot model {reason}: the proof is inconclusive, not 'equivalent'",
        }
        for code, reason in _UNMODELLED_ACCESS.items()
        if code in found
    ]


def refuse_unmodelled(
    status: str,
    diagnostics: list[dict[str, str]],
    sides_path: str | None,
    access_paths: list[str],
    scan: Callable[[], SourceFacts],
) -> tuple[str, list[dict[str, str]], float]:
    """``inconclusive`` for a verdict an indexed access, a ``casex`` or a
    two-state type (``access_paths``, empty unless unknowns are modelled, and
    then ``scan`` reads the sources) or a three-valued ``z``
    (``sides_path``, ``None`` outside that mode) undermines. A counterexample
    the replay confirmed does not stand either: the replay runs the netlists
    in which these are already lowered. A ``scan`` that timed out leaves the
    verdict unchecked. The last item returned is the time ``scan`` took."""
    if status == "inconclusive":
        return status, diagnostics, 0.0
    facts = scan() if access_paths else None
    elapsed_s = 0.0 if facts is None else facts.elapsed_s
    found: list[dict[str, str]] = []
    if facts is not None and facts.timed_out:
        found = [
            {"severity": "error", "code": "process_timeout", "message": facts.timed_out}
        ]
    elif facts is not None:
        found = access_diagnostics(access_paths, facts)
    if not found and sides_path is not None:
        wired = facts is not None and facts.wired_primitive
        diagnostic = tristate_diagnostic(sides_path, status, wired)
        found = [] if diagnostic is None else [diagnostic]
    if not found:
        return status, diagnostics, elapsed_s
    return "inconclusive", [*diagnostics, *found], elapsed_s


def _literal_z_bits(module: dict[str, Any]) -> set[tuple[str, int]]:
    return {
        (name, index)
        for name, port in module["ports"].items()
        for index, bit in enumerate(port["bits"])
        if bit == "z"
    }


def tristate_diagnostic(
    sides_json_path: str, status: str, wired_primitive: bool = False
) -> dict[str, str] | None:
    """The ``tristate_unsupported`` diagnostic when the three-valued proof
    cannot stand for a high-impedance value in the elaborated designs, else
    ``None``. ``sat`` has no ``z``:

    * a ``z`` constant feeding any cell (``a ? 1'bz : 1'b0``) is not kept
      apart from the other values, whatever the ``status``;
    * with ``wired_primitive`` (the sources hold a ``buf`` or ``bufif1`` that
      may now be a plain wire), neither is any ``z`` or undriven net;
    * one wired straight to an output is compared as written only when the
      whole port is constant; beside a signal on a bus it is solved as ``0``.
      An ``equivalent`` verdict therefore does not stand if only one side has
      a literal ``z`` on that bit."""
    try:
        with open(sides_json_path, encoding="utf-8") as handle:
            modules = json.load(handle)["modules"]
        conditional = any(map(_feeds_z, modules.values()))
        floating = wired_primitive and any(
            _literal_z_bits(module) or _reads_undriven(module)
            for module in modules.values()
        )
        one_sided = status == "equivalent" and (
            _literal_z_bits(modules["gold"]) != _literal_z_bits(modules["gate"])
        )
    except (OSError, ValueError, KeyError) as exc:
        raise EquivError(f"could not read the designs yosys wrote: {exc}") from exc
    if conditional:
        reason = (
            "a high-impedance value that passes through logic "
            "(tri-state, e.g. a ? 1'bz : b)"
        )
    elif floating:
        reason = (
            "a gate primitive that Yosys can lower to a plain wire (buf, bufif1, "
            "one-input and/or/xor) in a design with a z or undriven net"
        )
    elif one_sided:
        reason = "a literal z on an output bit where the other side has none"
    else:
        return None
    return {
        "severity": "error",
        "code": "tristate_unsupported",
        "message": f"request.{THREE_VALUED_FIELD} cannot model {reason}: the "
        "proof is inconclusive, not 'equivalent'",
    }


def policy_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The cheap-mode ``--check`` entries: the report's echo of each field
    against what this request selects. Neither having one adds no entry."""
    policy = resolve_policy(request_doc, request_doc.get("engine", POLICY_ENGINE))
    current = policy.echo()
    return [
        {
            "field": field,
            "expected": committed.get(field),
            "actual": current.get(field),
            "match": committed.get(field) == current.get(field),
        }
        for field in (ASSUME_FIELD, THREE_VALUED_FIELD)
        if field in committed or field in current
    ]

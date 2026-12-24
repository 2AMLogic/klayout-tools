"""Issue #10915: SDF ``TIMINGCHECK`` monitors for ``klt functional-verification``.

Icarus Verilog drops every ``TIMINGCHECK`` section of an annotated SDF (the
``timingcheck`` dropped class, issue #1102) and answers a cell model's own
``$setup``/``$hold`` with ``Timing checks are not supported.`` (13.0), so an
annotated run said nothing about setup, hold, recovery, removal or width
limits. With ``options.sdf.timing_checks: true`` the ``TIMINGCHECK`` entries
of the files ``$sdf_annotate`` read become Verilog monitors in one more
elaboration root, ``klt_sdf_timing_checks``, compiled beside the bench: each
watches the annotated cell pins through a hierarchical reference, compares
event separations in femtoseconds against the selected corner's limit, and
logs what it compared and what violated. The sibling
``functional_verification_sdf_timing_report`` turns that log into
``environment.sdf.timing_checks`` and fails the run on any violation. The
SDF itself is unchanged: ``dropped.timingcheck`` keeps its meaning.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, Decimal
from typing import Any

from . import sdf_syntax
from ._text import read_text
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_sdf_rename import _sdf_divider, _split_sdf_path
from .functional_verification_sdf_unit_syntax import (
    _SDF_CELL_RE,
    _sdf_cell_target,
    _sdf_timescale,
    _unit_fs,
)

TIMING_CHECKS_MODULE = "klt_sdf_timing_checks"
TIMING_CHECKS_LOG = "klt_sdf_timing_checks.log"
#: The ``tests`` entry a run with violations gains, so the verdict and its
#: counts stay consistent while every bench test still shows ``passed``.
TIMING_CHECKS_TEST = "sdf_timing_checks"
TIMING_CHECKS_PLUSARG = "klt_sdf_timing_checks"

#: ``TIMINGCHECK`` kinds the monitors evaluate, each with the sub-checks its
#: limits belong to, in the order the SDF writes them.
_EVALUATED_KINDS: dict[str, tuple[str, ...]] = {
    "SETUP": ("setup",),
    "HOLD": ("hold",),
    "SETUPHOLD": ("setup", "hold"),
    "RECOVERY": ("recovery",),
    "REMOVAL": ("removal",),
    "RECREM": ("recovery", "removal"),
    "WIDTH": ("width",),
}
#: Kinds no monitor is written for: each needs a reference the monitors do
#: not model (a free-running period, a second clock, a data-to-data constraint).
_UNEVALUATED_KINDS = ("PERIOD", "SKEW", "BIDIRECTSKEW", "NOCHANGE")
_CORNERS = ("min", "typ", "max")
_OPPOSITE_EDGE = {"posedge": "negedge", "negedge": "posedge"}

#: Reasons a declared check can be unevaluated for.
UNSUPPORTED_CHECK = "unsupported_check"
UNSUPPORTED_FORM = "unsupported_form"
UNRESOLVED = "unresolved"
EVENTS_NEVER_SEEN = "events_never_seen"

_SDF_TIMINGCHECK_RE = re.compile(r"\(\s*TIMINGCHECK\b", re.IGNORECASE)
_CLAUSE_KEYWORD_RE = re.compile(r"\s*([A-Za-z]+)")
_BARE_TOKEN_RE = re.compile(r"\S+")
_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")
_PIN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_$]*)(?:\[(\d+)\])?")


@dataclass(frozen=True)
class _Pin:
    """A timing-check port: its edge keyword (``""`` when unqualified) and
    its Verilog spelling (a plain port, or ``name[bit]``)."""

    edge: str
    name: str

    @property
    def sdf(self) -> str:
        return f"{self.edge} {self.name}" if self.edge else self.name


@dataclass(frozen=True)
class _Declared:
    """One ``TIMINGCHECK`` entry of the annotated SDF, as the report names
    it: monitorable once ``refs`` (full hierarchical references, one per
    pin) is set, else unevaluated for ``reason``, with the specific
    ``detail``."""

    ident: int
    kind: str
    celltype: str
    instance: str
    reason: str | None = None
    detail: str = ""
    pins: tuple[_Pin, ...] = ()
    limits_fs: tuple[int, ...] = ()
    refs: tuple[str, ...] = ()
    #: Sub-check indices a ``RECREM`` half reports under (internal).
    subs: tuple[int, ...] = ()


def _items(text: str, syntax: str, start: int, end: int) -> list[tuple]:
    """A check entry's direct children from ``start`` (past its kind keyword)
    in order: ``("token", word)`` for a bare word between them, ``("clause",
    keyword, rest)`` for a clause. Words are cut from the original text at
    the masked syntax's offsets, so an escaped pin keeps its spelling while a
    comment never becomes a token."""
    items: list[tuple] = []
    position = start
    for clause_start, clause_end in sdf_syntax.child_clauses(syntax, position):
        for match in _BARE_TOKEN_RE.finditer(syntax, position, clause_start):
            items.append(("token", text[match.start() : match.end()]))
        keyword = _CLAUSE_KEYWORD_RE.match(syntax, clause_start + 1)
        rest = text[keyword.end() if keyword else clause_start + 1 : clause_end - 1]
        items.append(("clause", keyword[1].lower() if keyword else "", rest.strip()))
        position = clause_end
    for match in _BARE_TOKEN_RE.finditer(syntax, position, end - 1):
        items.append(("token", text[match.start() : match.end()]))
    return items


def _corner_member(rvalue: str, corner: str) -> Decimal | None:
    """The member of an rvalue the corner selects, or ``None`` when the
    rvalue defines none: a ``min:typ:max`` triplet by position, a single
    value for every corner, and a two-member value only at a corner it
    names."""
    members = [member.strip() for member in rvalue.split(":")]
    if len(members) == 1:
        chosen = members[0]
    elif len(members) == 3:
        chosen = members[_CORNERS.index(corner)]
    elif len(members) == 2 and corner != "typ":
        chosen = members[0 if corner == "min" else 1]
    else:
        return None
    return Decimal(chosen) if _NUMBER_RE.fullmatch(chosen) else None


def _limit_fs(rvalue: str, corner: str, unit_fs: int) -> int | None:
    """The selected member in integer femtoseconds, rounded up so a
    separation shorter than the limit can never read as meeting it."""
    member = _corner_member(rvalue, corner)
    if member is None or member < 0:
        return None
    return int((member * unit_fs).to_integral_value(rounding=ROUND_CEILING))


def _ports_and_limits(items: list[tuple]) -> tuple[list[_Pin], list[str]] | None:
    """A check entry's ``(ports, rvalues)`` in order -- a bare word is a
    port unless it is a number, an edge clause a port, a number-only clause
    an rvalue -- or ``None`` for a clause the monitors cannot read (a
    condition, an edge list)."""
    pins: list[_Pin] = []
    rvalues: list[str] = []
    for item in items:
        if item[0] == "token" and _NUMBER_RE.fullmatch(item[1]):
            rvalues.append(item[1])
        elif item[0] == "token":
            pins.append(_Pin("", item[1]))
        elif item[1] in _OPPOSITE_EDGE and len(item[2].split()) == 1:
            pins.append(_Pin(item[1], item[2]))
        elif item[0] == "clause" and item[1] == "":
            rvalues.append(item[2])
        else:
            return None
    return pins, rvalues


def _plain_pin(pin: _Pin) -> _Pin | None:
    """``pin`` with SDF escapes removed, when it names a plain port or a
    bit-select of one (``D[0]``); else ``None``."""
    match = _PIN_RE.fullmatch(re.sub(r"\\(.)", r"\1", pin.name))
    if match is None:
        return None
    return _Pin(pin.edge, match[1] + (f"[{match[2]}]" if match[2] else ""))


def _parse_entry(
    text: str, syntax: str, start: int, end: int, **context: Any
) -> _Declared:
    """Read one ``TIMINGCHECK`` child clause into a :class:`_Declared`:
    its ports and the selected corner's limits, or the reason the monitors
    do not implement its form. ``context`` carries ``ident``, ``celltype``,
    ``instance``, ``corner`` and ``unit_fs``."""
    keyword = _CLAUSE_KEYWORD_RE.match(syntax, start + 1)
    kind = keyword[1].upper() if keyword else ""
    head = _Declared(context["ident"], kind, context["celltype"], context["instance"])
    if kind in _UNEVALUATED_KINDS:
        return replace(head, reason=UNSUPPORTED_CHECK, detail=f"{kind} check")
    if kind not in _EVALUATED_KINDS:
        return replace(head, reason=UNSUPPORTED_CHECK, detail=f"unknown check {kind}")

    def _unimplemented(detail: str) -> _Declared:
        return replace(head, reason=UNSUPPORTED_FORM, detail=detail)

    read = _ports_and_limits(
        _items(text, syntax, keyword.end() if keyword else start + 1, end)
    )
    if read is None:
        return _unimplemented("a clause it cannot read (a condition or an edge list)")
    pins, rvalues = read
    names = _EVALUATED_KINDS[kind]
    expected_pins = 1 if kind == "WIDTH" else 2
    if len(pins) != expected_pins or len(rvalues) != len(names):
        return _unimplemented(
            f"{len(pins)} port(s) and {len(rvalues)} limit(s), expected "
            f"{expected_pins} and {len(names)}"
        )
    plain = [_plain_pin(pin) for pin in pins]
    if None in plain:
        bad = pins[plain.index(None)]
        return _unimplemented(f"pin {bad.name} is not a plain port or bit-select")
    limits = [
        _limit_fs(rvalue, context["corner"], context["unit_fs"]) for rvalue in rvalues
    ]
    if None in limits:
        unreadable = rvalues[limits.index(None)]
        return _unimplemented(
            f"limit ({unreadable}) defines no non-negative value "
            f"at corner {context['corner']}"
        )
    return replace(
        head,
        pins=tuple(pin for pin in plain if pin is not None),
        limits_fs=tuple(limit for limit in limits if limit is not None),
    )


def _declare_timing_checks(sdf_paths: Sequence[str], corner: str) -> list[_Declared]:
    """Every ``TIMINGCHECK`` entry of ``sdf_paths`` in file order, numbered
    from 1 -- the numbering the generated monitors report under."""
    declared: list[_Declared] = []
    for path in sdf_paths:
        text = read_text(path)
        if text is None:
            raise FunctionalVerificationError(
                f"options.sdf.timing_checks: cannot read the SDF file {path!r} "
                "that $sdf_annotate reads"
            )
        syntax = sdf_syntax.mask_syntax(text)
        unit_fs = _unit_fs(_sdf_timescale(syntax))
        for start, end in sdf_syntax.file_clauses(syntax):
            if not _SDF_CELL_RE.match(syntax, start):
                continue
            celltype, instance = _sdf_cell_target(text, syntax, start, end)
            for section, _ in sdf_syntax.child_clauses(syntax, start + 1):
                if not _SDF_TIMINGCHECK_RE.match(syntax, section):
                    continue
                for entry_start, entry_end in sdf_syntax.child_clauses(
                    syntax, section + 1
                ):
                    context = dict(
                        ident=len(declared) + 1,
                        celltype=celltype or "",
                        instance=instance,
                        corner=corner,
                        unit_fs=unit_fs,
                    )
                    declared.append(
                        _parse_entry(text, syntax, entry_start, entry_end, **context)
                    )
    return declared


def _verilog_spellings(component: str) -> list[tuple[bool, str]]:
    """``(is an escaped identifier, Verilog spelling)`` for the forms an SDF
    instance component can take, most likely first: the plain name, and --
    unless its only escapes are brackets, which name a generate scope -- the
    escaped identifier of the same name (``\\_647_ ``)."""
    plain = re.sub(r"\\(.)", r"\1", component)
    if "\\" not in component or re.search(r"\\[\[\]]", component):
        return [(False, plain)]
    escaped = (True, plain)
    return [escaped, (False, plain)] if _PIN_RE.fullmatch(plain) else [escaped]


def _module_ports(source_paths: list[str], module: str) -> set[str] | None:
    """The port names of ``module``'s declaration, ANSI or not, or ``None``
    when no source declares it with a parenthesised port list."""
    from .functional_verification_sdf import _find_toplevel_header

    _, header = _find_toplevel_header(source_paths, module)
    if header is None:
        return None
    names = set()
    for item in header[1].split(","):
        words = item.split("=")[0].replace("[", " [").split()
        if words:
            names.add(
                words[-1] if words[0] in ("input", "output", "inout") else words[0]
            )
    return names


def _resolve_check(
    source_paths: list[str],
    source_texts: list[str],
    scope_module: str | None,
    divider: str,
    check: _Declared,
) -> _Declared:
    """Give a monitorable ``check`` its Verilog references, or mark it
    ``unresolved``: each component of its ``INSTANCE`` path must be an
    instance in the module the previous component's cell names, and its
    pins ports of the last. A check already unevaluated is returned as is."""
    from .functional_verification_sdf import _module_body

    if check.reason or not check.pins:
        return check
    module = scope_module
    prefix: list[str] = []
    for component in _split_sdf_path(check.instance, divider) if check.instance else []:
        body = _module_body(source_texts, module) if module else None
        found = None
        for escaped, spelling in _verilog_spellings(component):
            # `<module> <instance> (`; an escaped identifier keeps its
            # backslash and needs the terminating space before the paren.
            name = (
                r"\\" + re.escape(spelling) + r"\s+\("
                if escaped
                else r"(?<![\w$])" + re.escape(spelling) + r"\s*\("
            )
            match = re.search(
                r"([A-Za-z_][\w$]*)\s*(?:#\s*\([^;]*?\)\s*)?" + name, body or ""
            )
            if match:
                found = match[1], f"\\{spelling} " if escaped else spelling
                break
        if found is None:
            return replace(
                check,
                reason=UNRESOLVED,
                detail=f"instance {check.instance} is not an instance path of "
                f"module {module or scope_module!r}",
            )
        module, spelling = found
        prefix.append(spelling)
    ports = _module_ports(source_paths, module) if module else None
    if ports is None or any(pin.name.split("[")[0] not in ports for pin in check.pins):
        return replace(
            check,
            reason=UNRESOLVED,
            detail=f"its pins are not all ports of module {module!r}",
        )
    return replace(
        check, refs=tuple(".".join([*prefix, pin.name]) for pin in check.pins)
    )


def _resolve_sdf_extras(sdf: dict[str, Any]) -> dict[str, Any]:
    """The optional keys of a resolved ``options.sdf`` block: ``scope`` when
    set, and ``timing_checks: True`` only when that opt-in is true (absent,
    not ``false``, when off, so a run that did not ask for it resolves
    exactly as before the field existed; issue #10915)."""
    extras: dict[str, Any] = {}
    if sdf.get("scope") is not None:
        from .functional_verification_sdf import _validate_sdf_scope

        extras["scope"] = _validate_sdf_scope(sdf["scope"])
    timing_checks = sdf.get("timing_checks", False)
    if not isinstance(timing_checks, bool):
        raise FunctionalVerificationError(
            "request.options.sdf.timing_checks must be true or false"
        )
    if timing_checks:
        extras["timing_checks"] = True
    return extras


def prepare_timing_checks(
    sdf: dict[str, Any],
    sources: list[str],
    build_args: list[str],
    hdl_toplevel: str,
    verilog_tb: dict[str, Any] | None,
    output_dir: str,
) -> tuple[list[str], list[str]]:
    """``(sources, build_args)`` with the timing-check monitors appended
    when ``options.sdf.timing_checks`` is on; both unchanged otherwise.

    The monitors read the SDF copies ``$sdf_annotate`` reads
    (``annotate_paths``, so an escaped-divider rename is already in their
    names) against the sources of the build they join; the plan is stashed
    on ``sdf`` for the report. The log is removed first so a run never
    reads a previous one's."""
    # Imported here: the Verilog writer reads this module's declarations.
    from .functional_verification_sdf import (
        _read_verilog_source_texts,
        _resolve_sdf_scope_module,
    )
    from .functional_verification_sdf_pipeline import _sdf_annotate_scope
    from .functional_verification_sdf_timing_verilog import _monitor_text

    if not sdf.get("timing_checks"):
        return sources, build_args
    annotated: list[str] = sdf.get("annotate_paths") or []
    declared = _declare_timing_checks(annotated, sdf["corner"])
    source_texts = _read_verilog_source_texts(sources)
    scope_module = _resolve_sdf_scope_module(
        source_texts, hdl_toplevel, sdf.get("scope")
    )
    divider = _sdf_divider(read_text(annotated[0]) or "") if annotated else "."
    checks = [
        _resolve_check(sources, source_texts, scope_module, divider, check)
        for check in declared
    ]
    prefix = _sdf_annotate_scope(verilog_tb, sdf.get("scope"))
    checks = [
        replace(check, refs=tuple(f"{prefix}.{ref}" for ref in check.refs))
        for check in checks
    ]
    os.makedirs(output_dir, exist_ok=True)
    log_path = os.path.join(output_dir, TIMING_CHECKS_LOG)
    if os.path.lexists(log_path):
        os.remove(log_path)
    module_path = os.path.join(output_dir, f"{TIMING_CHECKS_MODULE}.v")
    with open(module_path, "w", encoding="utf-8") as handle:
        handle.write(_monitor_text(checks, log_path))
    sdf["timing_checks_plan"] = (checks, log_path)
    return [*sources, module_path], [*build_args, "-s", TIMING_CHECKS_MODULE]

"""Where the conditional-path wrapper (issue #11246) may retype an instance:
in an annotation scope module that is provably elaborated exactly once, at
the one plain declaration of the instance in it. The instance may be an
escaped identifier the SDF spells with ``\\`` escapes (issue #11653); only
its module-type token is rewritten, so its name stays as declared.

Retyping rewrites the module's body, so it reaches every elaboration of that
module -- including ones outside the annotation scope. :func:`_scope` counts
them statically and fails closed: the module and every module above it must
be instantiated at most once, each time as one plain instance that no
generate construct encloses, and nothing may hide an instantiation from the
count (an `` `include ``, a macro body naming the module, or a build argument
that adds sources).
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .functional_verification_sdf_cond_model import (
    is_flat_module,
    mask_escaped_names,
    module_chunk,
    strip_comments,
    strip_verilog,
)
from .functional_verification_sdf_cond_plan import _Uncovered
from .functional_verification_sdf_rename import (
    _VERILOG_SIMPLE_IDENT_RE,
    _sdf_escaped_identifier,
)
from .functional_verification_sdf_unit_syntax import _sdf_matching_paren

_INCLUDE_RE = re.compile(r"`include\b")
#: A macro definition with its backslash-continued lines.
_DEFINE_RE = re.compile(r"`define\b(?:\\\r?\n|\\.|[^\n\\])*")
#: Build arguments that bring in Verilog the request's sources do not list:
#: library directories and files, command files, and positional sources.
_ADDS_SOURCES_RE = re.compile(r"-[ylcf]|(?![-+]).*\.(?:v|vh|vl|sv)\Z")
_MODULE_HEAD_RE = re.compile(
    r"(?<![\w$])(?:macro)?module\s+(?:(?:static|automatic)\s+)?"
    r"([A-Za-z_][A-Za-z0-9_$]*)"
)
#: What precedes a module name that is a declaration or an end label.
_DECLARING_RE = re.compile(r"(?<![\w$])(?:(?:macro)?module|endmodule\s*:)\s*\Z")
#: What may precede a module item. ``)``, ``:`` and ``else`` do not: they
#: open the unbracketed body of a generate ``if``, ``for`` or ``case``.
_ITEM_BOUNDARY_RE = re.compile(
    r"(?:;|(?<![\w$])(?:end|endgenerate|endcase|endfunction|endtask|endspecify))\Z"
)
_OPENER_RE = re.compile(r"(?<![\w$])(?:begin|generate|case[xz]?|randcase)(?![\w$])")
_CLOSER_RE = re.compile(r"(?<![\w$])(?:end|endgenerate|endcase)(?![\w$])")


class _Scope(NamedTuple):
    """The annotation scope's module, ready to be rewritten: which stripped
    source holds it, its chunk, that chunk's offset in the source, its name,
    and the same chunk with escaped names opaque, for structural checks."""

    host: int
    chunk: str
    offset: int
    name: str
    structure: str


def _word(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")


def _sites(visible: list[str], name: str) -> list[tuple[int, int]]:
    """``(source index, offset)`` of every place module ``name`` is written
    as an instantiation: followed by ``#``, or by an instance name."""
    pattern = re.compile(
        rf"(?<![\w$.]){re.escape(name)}(?![\w$])(?=\s*[#\\]|\s+[A-Za-z_])"
    )
    return [
        (index, match.start())
        for index, text in enumerate(visible)
        for match in pattern.finditer(text)
        if not _DECLARING_RE.search(text, 0, match.start())
    ]


def _parent(text: str, position: int, name: str) -> str | None:
    """The module that instantiates ``name`` at ``position`` of the stripped
    ``text`` exactly once per elaboration of itself, or ``None`` unless the
    statement there is one plain instance that is a module item."""
    head = re.compile(
        rf"{re.escape(name)}(?![\w$])\s+[A-Za-z_][A-Za-z0-9_$]*\s*\("
    ).match(text, position)
    if head is None:
        return None
    close = _sdf_matching_paren(text, head.end() - 1)
    if not text[close + 1 :].lstrip().startswith(";"):
        return None
    before = text[:position].rstrip()
    modules = list(_MODULE_HEAD_RE.finditer(before))
    if not modules or not _ITEM_BOUNDARY_RE.search(before):
        return None
    body = before[modules[-1].end() :]
    if _word("endmodule").search(body):
        return None
    if len(_OPENER_RE.findall(body)) != len(_CLOSER_RE.findall(body)):
        return None
    return modules[-1][1]


def _ambiguity(
    visible: list[str], stripped: list[str], scope: str, allowed: set[int]
) -> str | None:
    """Why module ``scope`` is not provably elaborated exactly once, or
    ``None`` when it is."""
    word = _word(scope)
    occurrences = sum(len(word.findall(text)) for text in visible)
    sites = _sites(visible, scope)
    if occurrences not in allowed or len(sites) != occurrences - 1:
        return (
            f"module {scope!r} is instantiated {occurrences - 1} time(s), so its "
            "body cannot be rewritten for one instance"
        )
    name, seen = scope, {scope}
    while True:
        for text in visible:
            if any(_word(name).search(body) for body in _DEFINE_RE.findall(text)):
                return (
                    f"a `define names module {name!r}, so the instances of module "
                    f"{scope!r} cannot be counted"
                )
        if not sites:
            return None
        parent = None
        if len(sites) == 1:
            index, position = sites[0]
            if stripped[index].startswith(name, position):
                parent = _parent(stripped[index], position, name)
        if parent is None or parent in seen:
            return (
                f"module {scope!r} is not provably elaborated once: module "
                f"{name!r} is not instantiated as one plain instance outside "
                "any generate construct"
            )
        name = parent
        seen.add(name)
        sites = _sites(visible, name)


def _scope(
    raws: list[str], scope: str, allowed: set[int], build_args: list[str]
) -> _Scope | str:
    """The scope module at ``scope``, or why it cannot be rewritten: it is
    not declared exactly once, it is not a flat structural netlist, or it is
    not provably elaborated once. ``allowed`` holds how often its name may
    occur: once for its declaration plus the instances of it the sources may
    hold (none for a DUT that is the root, one for a bench's or a parent's
    instance)."""
    # Both are structural views: an escaped name is one opaque token.
    visible = [mask_escaped_names(strip_comments(raw)) for raw in raws]
    stripped = [strip_verilog(text) for text in visible]
    chunks = [module_chunk(text, scope) for text in stripped]
    hosts = [index for index, chunk in enumerate(chunks) if chunk is not None]
    if len(hosts) != 1:
        return (
            f"the annotation scope's module {scope!r} is not declared exactly "
            "once in request.sources"
        )
    chunk = next(chunk for chunk in chunks if chunk is not None)
    if not is_flat_module(chunk):
        return f"module {scope!r} is not a flat structural netlist"
    if any(_INCLUDE_RE.search(text) for text in visible):
        return (
            "request.sources uses `include, so the instances of module "
            f"{scope!r} cannot be counted"
        )
    added = [arg for arg in build_args if _ADDS_SOURCES_RE.match(arg)]
    if added:
        return (
            f"options.build_args holds {added[0]!r}, which can add Verilog klt "
            f"does not read, so the instances of module {scope!r} cannot be counted"
        )
    ambiguity = _ambiguity(visible, stripped, scope, allowed)
    if ambiguity is not None:
        return ambiguity
    offset = stripped[hosts[0]].index(chunk)
    spelled = strip_verilog(raws[hosts[0]])[offset : offset + len(chunk)]
    return _Scope(hosts[0], spelled, offset, scope, chunk)


def _declaration(celltype: str, instance: str, divider: str) -> re.Pattern[str]:
    """The module-type token and instance name of a ``celltype instance (``
    declaration of the instance the SDF spells ``instance``: the identifier
    itself, or -- for one escaped SDF component -- the Verilog name it
    spells, as the escaped identifier the netlist declares it by (``\\name``
    ended by whitespace) or, only when the name is a simple identifier, as
    that (``u\\$1`` names ``u$1``). A bare ``q_reg[2]`` is not the name
    ``\\q_reg[2]`` but an array of instances ``q_reg``."""
    head = rf"(?<![\w$.]){re.escape(celltype)}(?![\w$])\s+"
    name = _sdf_escaped_identifier(instance, divider)
    if name is None:
        return re.compile(head + rf"{re.escape(instance)}(?![\w$])\s*\(")
    spelled = rf"\\{re.escape(name)}(?=\s)"
    if _VERILOG_SIMPLE_IDENT_RE.fullmatch(name):
        spelled = rf"(?:{spelled}|{re.escape(name)}(?![\w$]))"
    return re.compile(head + spelled + r"\s*\(")


def _locate(
    scope: _Scope, celltype: str, instance: str, divider: str
) -> tuple[int, int, int]:
    """``(source index, start, end)`` of the module-type token of the one
    plain ``celltype instance (`` declaration that is a module item of the
    scope module; raises :class:`_Uncovered` for every other placement."""
    found = list(_declaration(celltype, instance, divider).finditer(scope.chunk))
    if len(found) != 1:
        raise _Uncovered(
            f"{celltype} {instance} is not declared once as a plain single "
            f"instance in module {scope.name!r}"
        )
    match = found[0]
    close = _sdf_matching_paren(scope.structure, match.end() - 1)
    before = scope.structure[: match.start()].rstrip()
    after = scope.structure[close + 1 :].lstrip()
    if not before.endswith(";") or not after.startswith(";"):
        raise _Uncovered(
            f"instance {instance!r} of {celltype} is not a module item of its own "
            "in the annotation scope"
        )
    return (
        scope.host,
        scope.offset + match.start(),
        scope.offset + match.start() + len(celltype),
    )

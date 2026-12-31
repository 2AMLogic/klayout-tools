"""Name pairing for the pre-placement repair proof (#11118).

The mapped netlist keeps the design hierarchy. OpenROAD's export is flat and
calls ``r0`` inside instance ``u_bank`` ``u_bank/r0``, but Yosys ``flatten``
calls it ``u_bank.r0`` unless told otherwise, so ``klt equiv`` paired no
registers across a hierarchy boundary. The proof therefore flattens with
:data:`SEPARATOR`.

That is only sound naming when joining the hierarchy with the separator gives
every object its own name. A Verilog escaped identifier may itself contain
``/``; OpenROAD then writes two objects under one name (which connects them)
and Yosys renames one of them. Such a netlist fails here.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from ._verilog_text import split_top_level, split_verilog_modules
from .openroad_verilog import parameter_override_blocks
from .synthesize_abc_stages import SynthesizeError

#: OpenROAD's hierarchy divider in the flat names it writes.
SEPARATOR = "/"

_NAME = r"(?:\\\S+|[A-Za-z_][\w$]*)"
_MODULE = re.compile(rf"module\s+({_NAME})")
_DECLARATION = re.compile(
    r"(?:input|output|inout|wire|reg|tri|supply0|supply1)\b\s*(?:signed\b\s*)?"
    r"(?:\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\])?(.*)",
    re.S,
)
# The tokens whose text may look like punctuation. They are scanned left to
# right, so a comment or attribute marker inside an escaped identifier stays
# part of the name, as does `=`, `;` or a parenthesis.
_TOKEN = re.compile(
    r'(?P<name>\\\S+)|(?P<string>"(?:\\.|[^"\\])*")'
    r"|//[^\n]*|/\*.*?\*/|\(\*.*?\*\)",
    re.S,
)
_NOT_AN_OBJECT = re.compile(r"(?:assign|defparam)\b")
# `cell name (...)` or `cell #(...) name (...)`; the parameter list is skipped
# by taking the last name before the connection list's opening parenthesis.
_INSTANCE = re.compile(
    rf"({_NAME})\s+(?:#\s*\(.*\)\s*)?({_NAME})\s*\((?:\s*\..*)?\s*\)", re.S
)

#: ``(nets, instances)``: ``{name: its bit names}`` and ``[(instance, cell)]``.
_Module = tuple[dict[str, list[str]], list[tuple[str, str]]]


def _mask(text: str) -> tuple[str, list[str]]:
    """``text`` without comments, attributes or string contents and with each
    escaped identifier replaced by ``\\<index>`` into the returned names."""
    names: list[str] = []

    def replace(token: re.Match[str]) -> str:
        if token["name"]:
            names.append(token["name"][1:])
            return f"\\{len(names) - 1} "
        return '""' if token["string"] else " "

    return _TOKEN.sub(replace, text), names


def _plain(name: str, escaped: list[str]) -> str:
    name = name.strip()
    return escaped[int(name[1:])] if name.startswith("\\") else name


def _bits(name: str, msb: str | None, lsb: str | None) -> list[str]:
    if msb is None or lsb is None:
        return []
    low, high = sorted((int(msb), int(lsb)))
    return [f"{name}[{index}]" for index in range(low, high + 1)]


def _read_module(chunk: str, escaped: list[str]) -> tuple[str, _Module]:
    statements = split_top_level(chunk, seps=";")
    header = _MODULE.match(statements[0]) if statements else None
    if header is None:
        raise SynthesizeError("cannot read a module header of the mapped netlist")
    nets: dict[str, list[str]] = {}
    instances: list[tuple[str, str]] = []
    for statement in statements[1:]:
        if declaration := _DECLARATION.fullmatch(statement):
            msb, lsb, names = declaration.groups()
            for raw in split_top_level(names):
                name = _plain(raw.partition("=")[0], escaped)
                # `input a; wire a;` declares one net twice.
                nets[name] = nets.get(name) or _bits(name, msb, lsb)
        elif _NOT_AN_OBJECT.match(statement):
            continue
        elif instance := _INSTANCE.fullmatch(statement):
            name, cell = (_plain(instance[part], escaped) for part in (2, 1))
            instances.append((name, cell))
        else:
            raise SynthesizeError(
                f"cannot read a statement of the mapped netlist: {statement[:80]!r}"
            )
    return _plain(header[1], escaped), (nets, instances)


def _objects(
    modules: dict[str, _Module], top: str
) -> Iterator[tuple[str, tuple[str, ...], str]]:
    """Every object below ``top`` as ``(flat name, scope path, description)``."""
    pending: list[tuple[str, tuple[str, ...]]] = [(top, ())]
    while pending:
        module, scope = pending.pop()
        nets, instances = modules[module]
        where = f"in '{SEPARATOR.join(scope)}'" if scope else f"in module '{top}'"
        prefix = "".join(f"{part}{SEPARATOR}" for part in scope)
        for name, bits in nets.items():
            yield prefix + name, scope, f"net '{name}' {where}"
            for bit in bits:
                yield prefix + bit, scope, f"a bit of bus '{name}' {where}"
        for name, cell in instances:
            yield prefix + name, scope, f"instance '{name}' {where}"
            if cell in modules:
                pending.append((cell, (*scope, name)))


def _netlist_text(mapped: Path) -> str:
    try:
        return mapped.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise SynthesizeError(f"cannot read netlist '{mapped}': {exc}") from exc


def _modules(mapped: Path, text: str, top: str) -> dict[str, _Module]:
    """Every module of the ``mapped`` netlist's ``text``, ``top`` among them."""
    masked, escaped = _mask(text)
    chunks = split_verilog_modules(masked)[:-1]
    modules = dict(_read_module(chunk, escaped) for chunk in chunks)
    if top not in modules:
        raise SynthesizeError(f"netlist '{mapped}' has no module '{top}'")
    return modules


def flat_parameter_overrides(mapped: Path, top: str) -> dict[str, tuple[str, str]]:
    """``{flat instance name: (cell, "#( ... )")}``: the parameter overrides of
    the instances below ``top`` of the ``mapped`` netlist, under the names
    OpenROAD's flat export gives them (issue #11877). A submodule instantiated
    twice yields one entry per instance. Empty without overrides.

    Raises :class:`SynthesizeError` for an override that no instance takes.
    """
    text = _netlist_text(mapped)
    blocks = parameter_override_blocks(text)
    if not blocks:
        return {}
    modules = _modules(mapped, text, top)
    overrides: dict[str, tuple[str, str]] = {}
    reached: set[str] = set()
    placed: set[tuple[str, str]] = set()
    pending = [(top, "")]
    while pending:
        module, prefix = pending.pop()
        reached.add(module)
        for name, cell in modules[module][1]:
            if override := blocks.get((module, name)):
                overrides[prefix + name] = override
                placed.add((module, name))
            if cell in modules:
                pending.append((cell, f"{prefix}{name}{SEPARATOR}"))
    # A module outside the design has no instance in the export to lose one.
    unused = modules.keys() - reached
    if lost := sorted(key for key in blocks.keys() - placed if key[0] not in unused):
        module, name = lost[0]
        raise SynthesizeError(
            "cannot tie the parameter override of instance "
            f"'{name}' in module '{module}' to an instance of netlist '{mapped}'"
        )
    return overrides


def hierarchy_separator(mapped: Path, top: str, *, strict: bool) -> str | None:
    """The separator the proof must flatten with: :data:`SEPARATOR` when
    ``top`` of the ``mapped`` netlist instantiates a module it defines, else
    ``None`` (a flat netlist needs no name mapping).

    Raises :class:`SynthesizeError` when objects in two different scopes have
    the same flat name. ``strict`` also rejects that within one scope (a bus
    bit and an escaped scalar spelled alike), which only a proof can tell apart.
    """
    modules = _modules(mapped, _netlist_text(mapped), top)

    seen: dict[str, tuple[tuple[str, ...], str]] = {}
    for flat, scope, description in _objects(modules, top):
        other = seen.setdefault(flat, (scope, description))
        if other[1] != description and (strict or other[0] != scope):
            raise SynthesizeError(
                "preplacement repair cannot pair names across the hierarchy: "
                f"{other[1]} and {description} are both '{flat}' in a flat "
                "netlist; rename one of them"
            )
    hierarchical = any(cell in modules for _, cell in modules[top][1])
    return SEPARATOR if hierarchical else None

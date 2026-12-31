"""Read the active SPICE cards used to characterize a cell."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from ._spice_text import (
    circuit_lines,
    fold_spice_continuations,
    logical_lines,
    spice_lib_section,
    spice_lib_tokens,
    strip_spice_inline_comment,
)
from ._spice_tokens import spice_nodes, split_spice_tokens
from .sim_errors import SimError
from .sim_model_paths import resolve_lib_ref


def read_subckt_terminals(
    netlist_path: str, subckt: str, error_cls: type[Exception]
) -> tuple[str, ...]:
    """Return ``subckt``'s terminal names, in declaration order.

    The order is load-bearing: a SPICE ``X`` instance line is positional, so
    the generated testbench binds nodes by the position each terminal appears
    in here, never by the order the request happens to list pins in."""
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        raise error_cls(f"could not read '{netlist_path}': {exc}") from exc

    for line in fold_spice_continuations(lines):
        if not line.lstrip().lower().startswith(".subckt"):
            continue
        fields = split_spice_tokens(strip_spice_inline_comment(line))
        if fields[1:2] != [subckt] or fields[0].lower() != ".subckt":
            continue
        terminals = tuple(spice_nodes(positional(fields[2:])))
        if not terminals:
            raise error_cls(
                f"subcircuit '{subckt}' in '{netlist_path}' declares no terminals"
            )
        return terminals
    raise error_cls(
        f"no `.subckt {subckt}` found in '{netlist_path}' -- set "
        "the cell's `subckt` field if the subcircuit name differs from "
        "its `name`"
    )


def positional(tokens: list[str]) -> list[str]:
    """The tokens ahead of a card's ``name=value``/``PARAMS:`` tail."""
    for index, token in enumerate(tokens):
        if "=" in token or token.lower() == "params:":
            return tokens[:index]
    return tokens


@dataclass
class Definition:
    """One ``.subckt`` (or the top level): its ports and element cards."""

    ports: tuple[str, ...] = ()
    cards: list[tuple[str, bool]] = field(default_factory=list)  # card, in `.if`
    redefined: bool = False


@dataclass
class Netlist:
    """A netlist with its includes and selected ``.lib`` sections."""

    definitions: dict[str, Definition] = field(
        default_factory=lambda: {"": Definition()}
    )  # by lowercased name, "" for the top level
    declared: dict[str, str] = field(default_factory=dict)  # lowercased -> spelling
    # A body pin is a ground-substrate load only for a known NMOS. If scopes,
    # bins or conditional definitions disagree, keep the conservative verdict.
    nmos_models: set[str] = field(default_factory=set)
    other_models: set[str] = field(default_factory=set)
    unread: list[str] = field(default_factory=list)  # what could not be read
    done: set[tuple[str, str | None, str, bool]] = field(default_factory=set)

    def include_models(self, models: Netlist) -> None:
        """Bring the request's active model cards into this cell's scope."""
        self.declared.update(models.declared)
        self.unread.extend(models.unread)
        self.nmos_models.update(models.nmos_models)
        self.other_models.update(models.other_models)
        for name, definition in models.definitions.items():
            if not name:
                self.definitions[""].cards.extend(definition.cards)
            elif name in self.definitions:
                self.definitions[name].redefined = True
            else:
                # Shared across the batch. Deck expansion only reads definitions.
                self.definitions[name] = definition

    def read(
        self,
        path: str,
        stack: list[str],
        section: str | None = None,
        conditional: bool = False,
    ) -> None:
        """Read ``path``: the cards outside every ``.lib`` definition, or with
        ``section`` those inside that one."""
        scope = stack[-1] if stack else ""
        key = (os.path.realpath(path), section, scope, conditional)
        if key in self.done:
            return
        self.done.add(key)
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as handle:
                text = handle.read()
        except OSError:
            self.unread.append(path)
            return
        inside: str | None = None  # the `.lib` definition being passed over
        found, depth = section is None, 0
        for line in circuit_lines(logical_lines(text)):
            word = line.split(None, 1)[0].split("(", 1)[0].lower()
            if word in (".lib", ".endl"):
                args = _lib_args(line) if word == ".lib" else []
                if len(args) < 2:  # a definition opens or closes
                    inside = spice_lib_section(args[0]) if args else None
                    found = found or inside == section
                elif inside == section:  # a reference to another section
                    self.read(
                        _beside(path, args[0]),
                        stack,
                        spice_lib_section(args[1]),
                        conditional or depth > 0,
                    )
            elif inside != section:
                continue
            elif word in (".if", ".endif"):
                depth += 1 if word == ".if" else -1
            else:
                self._card(path, line, stack, conditional or depth > 0)
        if not found:
            self.unread.append(f"{path} section {section}")

    def _card(self, path: str, line: str, stack: list[str], conditional: bool) -> None:
        """Take one active card of the file ``path``."""
        word = line.split(None, 1)[0].lower()
        if not word.startswith("."):
            scope = stack[-1] if stack else ""
            self.definitions[scope].cards.append((line, conditional))
            return
        if word in (".include", ".inc"):
            target = line[len(word) :].strip().strip("\"'")
            self.read(_beside(path, target), stack, conditional=conditional)
            return
        if word == ".model":
            self._model(line, conditional)
            return
        if word not in (".subckt", ".ends", ".global"):
            return
        fields = split_spice_tokens(line)
        if word == ".subckt" and len(fields) > 1:
            name = fields[1].lower()
            if name in self.definitions:
                self.definitions[name].redefined = True
            else:
                ports = tuple(
                    port.lower() for port in spice_nodes(positional(fields[2:]))
                )
                self.definitions[name] = Definition(ports)
            stack.append(name)
        elif word == ".ends" and stack:
            stack.pop()
        elif word == ".global":
            for name in fields[1:]:
                self.declared.setdefault(name.lower(), name)

    def _model(self, line: str, conditional: bool) -> None:
        # The rest of a folded PDK model card can be thousands of characters.
        header = line.split(None, 3)
        if len(header) < 3:
            return
        name, kind = header[1].lower(), header[2].split("(", 1)[0].lower()
        known = (
            self.nmos_models
            if kind == "nmos" and not conditional
            else self.other_models
        )
        known.add(name)
        family, _, index = name.rpartition(".")
        if family and index.isdecimal():
            known.add(family)  # M cards can name the family of geometry-selected bins.


def _beside(path: str, target: str) -> str:
    """``target`` as a card of the file ``path`` names it."""
    target = os.path.expanduser(os.path.expandvars(target))
    return os.path.join(os.path.dirname(path), target)


def _lib_args(line: str) -> list[str]:
    return [token.group().strip("\"'") for _, token in spice_lib_tokens([line], 0)]


@dataclass
class ModelInputs:
    """A batch shares one corner. Read its model files once, on first use."""

    models: dict[str, Any] | None
    process: str | None
    request_dir: str

    @cached_property
    def netlist(self) -> Netlist:
        netlist = Netlist()
        if not isinstance(self.models, dict):
            return netlist
        selections: list[tuple[Any, str | None]] = [
            (self.models.get("param_file"), None)
        ]
        if self.process is not None:
            selections.append((self.models.get("lib"), spice_lib_section(self.process)))
        for ref, section in selections:
            if not isinstance(ref, str) or not ref:
                continue
            try:
                path = resolve_lib_ref(ref, self.models, self.request_dir)
            except SimError:
                # A runner can have a PDK that is unavailable on the submitter.
                netlist.unread.append(ref)
            else:
                netlist.read(path, [], section)
        return netlist

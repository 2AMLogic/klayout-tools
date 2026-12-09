"""``extracted_nets``: a measurement's schematic-to-extracted net map (issue #9560).

In testbench mode ``klt pex`` sends each measurement's expression to both
legs unchanged, so a probe of a DUT-internal net -- ``v(xdut.out1)`` --
resolves on the schematic leg and on no other: extraction names a net by its
labels, joined with ``|`` when several cells label one net (``outa|inb|outb``)
and ``$N`` when none does. ``sides: "schematic"`` (issue #6990) keeps the
schematic observation and gives up the comparison; promoting the net to a DUT
pin changes the DUT's declared interface to buy an observation.

A measurement may instead declare its own name map::

    {"name": "vout", "spice": ".meas tran vout FIND v(xdut.out1) AT=1u",
     "extracted_nets": {"out1": "outa|inb|outb"}}

On the extracted and device-only legs every ``<DUT instance>.<schematic
net>`` token of that measurement's ``spice`` card or ``expr`` is rewritten to
the mapped name; the schematic leg runs the expression as written. The DUT
instances are the testbench's ``X`` cards that call a circuit the DUT file
declares, so a node of the same name inside any other instance is never
touched.

A mapped name that is not a net of a leg's netlist is found before the leg
runs. The measurement is then left off that leg's request and its delta rows
are built as errors naming the net: the report says which net was missing in
klt's own words, where the engine would only report a failed measurement (an
``expr``, that it printed no value). Only a reported measurement can declare
a map, so a missing net always has a row to error. Everything here is text
processing over the request, the testbench body and the leg netlists.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ._spice_tokens import spice_nodes, split_spice_tokens
from ._text import read_text
from .pex_errors import PexError
from .pex_netlist_text import _logical_cards, _logical_lines
from .spice_flatten import SpiceFlattenError, _x_call

EXTRACTED_SIDES = ("extracted", "device-only")

ABSENT_NET_CODE = "extracted_net_missing"

_FIELDS = ("spice", "expr")

_NAME_CHAR = r"[\w.$|\\/#@!\[\]]"


@dataclass(frozen=True)
class Declaration:
    """One measurement's validated ``extracted_nets``.

    ``where`` locates the measurement in its request (``measurements[1]``,
    ``pulse.measurements[0]``) and ``name`` is its reported name. ``field``
    is the key of the rewritten text and ``original`` that text as written;
    once resolved, ``instances`` are the testbench's DUT instances and
    ``rewritten`` the text the extracted legs run.
    """

    where: str
    name: str
    field: str
    original: str
    mapping: dict[str, str]
    instances: tuple[str, ...] = ()
    rewritten: str = ""

    def resolved(self, instances: tuple[str, ...]) -> Declaration:
        """This declaration against the DUT ``instances``: every key has to
        occur in ``original`` as ``<instance>.<key>``, and all occurrences
        are then rewritten in one pass, so no rewrite can feed a later one
        (the way ``--tie-net`` applies a chain).
        """
        for key in self.mapping:
            if _pattern(instances, (key,)).search(self.original) is None:
                raise PexError(
                    f"measurement {self.name!r} ({self.where}.extracted_nets) names "
                    f"schematic net {key!r}, which its {self.field!r} text does not "
                    f"reference as '<DUT instance>.{key}'"
                    + (
                        f" -- this testbench instantiates the DUT as "
                        f"{', '.join(instances)}"
                        if instances
                        else " -- this testbench has no X card calling a circuit of "
                        "its DUT file"
                    )
                )
        by_key = {key.casefold(): target for key, target in self.mapping.items()}
        rewritten = _pattern(instances, tuple(self.mapping)).sub(
            lambda match: f"{match.group(1)}.{by_key[match.group(2).casefold()]}",
            self.original,
        )
        return replace(self, instances=instances, rewritten=rewritten)

    def absent_from(self, names: frozenset[str] | None) -> tuple[str, ...]:
        """The schematic nets whose mapped name is not a token of ``names``
        (``None`` for a leg with no netlist: nothing is absent). A name with
        a hierarchy separator is sought by its last component, the node an
        ``xsub.out``-style path ends at."""
        if names is None:
            return ()
        return tuple(
            key
            for key, target in self.mapping.items()
            if target.rsplit(".", 1)[-1].casefold() not in names
        )

    def absent_message(self, keys: Sequence[str]) -> str:
        """Why ``keys`` kept this measurement off a leg, naming each net."""
        return "; ".join(
            f"extracted_nets maps {key!r} to {self.mapping[key]!r}, which is not "
            "a net of the extracted netlist"
            for key in keys
        )

    def disclosure(self) -> dict[str, Any]:
        """The row's additive ``extracted_nets`` block: the map and both texts."""
        return {
            "nets": dict(self.mapping),
            "schematic": self.original,
            "extracted": self.rewritten,
        }


@dataclass(frozen=True)
class NetMaps:
    """Every ``extracted_nets`` declaration of one testbench, keyed by
    reported measurement name. ``left_out`` maps each extracted leg to the
    measurements kept off its request, each with the schematic nets missing
    from that leg's netlist."""

    declarations: dict[str, Declaration] = field(default_factory=dict)
    left_out: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)

    def resolve(self, body_text: str | None, dut_circuits: frozenset[str]) -> NetMaps:
        """Check every declared schematic net is reached through a DUT
        instance of the testbench ``body_text`` and record each declaration's
        rewritten text. ``None`` body text -- a testbench that could not be
        read -- leaves the declarations as they are: the check that reports
        the unreadable testbench stops the run before any leg. ``dut_circuits``
        are the case-folded names of the circuits the DUT file declares."""
        if body_text is None:
            return self
        instances = dut_instances(body_text, dut_circuits)
        return replace(
            self,
            declarations={
                name: decl.resolved(instances)
                for name, decl in self.declarations.items()
            },
        )

    def plan(self, names: Mapping[str, frozenset[str] | None]) -> NetMaps:
        """Bind the declarations to the extracted legs: ``names[side]`` are
        the name tokens of the netlist that leg reads, and a measurement
        whose mapped net is missing there is left off that leg."""
        left_out = {
            side: {
                name: keys
                for name, decl in self.declarations.items()
                if (keys := decl.absent_from(names.get(side)))
            }
            for side in EXTRACTED_SIDES
        }
        return replace(self, left_out=left_out)

    def apply(self, request: dict[str, Any], side: str) -> None:
        """Make ``request`` -- a leg's deep copy of the testbench request --
        what that leg runs: mapped texts rewritten, the measurements left off
        ``side`` removed."""
        left_out = self.left_out.get(side, {})
        for group, prefix in _groups(request):
            specs = _leg_specs(
                group.get("measurements"), prefix, self.declarations, left_out
            )
            if specs is not None:
                group["measurements"] = specs

    def disclose(self, rows: list[dict[str, Any]]) -> None:
        """Add the ``extracted_nets`` block to every row of a mapped measurement."""
        for row in rows:
            decl = self.declarations.get(row["measurement"])
            if decl is not None:
                row["extracted_nets"] = decl.disclosure()


NONE = NetMaps()


def _pattern(instances: Sequence[str], keys: Sequence[str]) -> re.Pattern[str]:
    """``<DUT instance>.<key>`` for any of ``instances`` and ``keys``, as one
    whole node token at any hierarchy depth (``x1.xdut.out1`` too), compared
    case-insensitively as ngspice compares names. Either neighbouring
    character has to be outside ``_NAME_CHAR``, so ``out1`` never matches
    inside ``out10``, ``xout1`` or ``out1_x``; the class is deliberately
    wide, because a character left out could split a real name, while every
    character missing from it (whitespace, parentheses, comma, operators)
    already separates."""
    names = "|".join(re.escape(instance) for instance in instances)
    alternatives = "|".join(re.escape(key) for key in keys)
    return re.compile(
        rf"(?:(?<!{_NAME_CHAR})|(?<=\.))({names})\.({alternatives})(?!{_NAME_CHAR})",
        re.IGNORECASE,
    )


def dut_instances(body_text: str, dut_circuits: frozenset[str]) -> tuple[str, ...]:
    """Instance names of the ``X`` cards of ``body_text`` whose subcircuit
    is one of ``dut_circuits`` (case-folded), in file order."""
    found: dict[str, None] = {}
    for line in _logical_lines(body_text):
        tokens = split_spice_tokens(line)
        if not tokens or tokens[0][0].upper() != "X":
            continue
        try:
            _nodes, target, _params = _x_call(tokens)
        except SpiceFlattenError:
            continue
        if target.casefold() in dut_circuits:
            found.setdefault(tokens[0], None)
    return tuple(found)


def netlist_names(netlist_path: str) -> frozenset[str] | None:
    """Every case-folded name token of the netlist at ``netlist_path``, or
    ``None`` when it cannot be read (nothing is then found absent, and the
    engine reports the leg). Pins and nodes are tokens, and so are model
    names and parameter values: the extra names only ever defer to the
    engine's own error, whereas a node missed here would be reported absent
    although it exists."""
    text = read_text(netlist_path)
    if text is None:
        return None
    return frozenset(
        token.casefold()
        for card in _logical_cards(text)
        for token in spice_nodes(split_spice_tokens(card)[1:])
    )


def declarations(request: Mapping[str, Any]) -> NetMaps:
    """Validate every ``extracted_nets`` the request declares, from the
    request alone, before extraction; :data:`NONE` when it declares none."""
    found: dict[str, Declaration] = {}
    for group, prefix in _groups(dict(request)):
        specs = group.get("measurements")
        if not isinstance(specs, list):
            continue
        for index, spec in enumerate(specs):
            if isinstance(spec, dict) and "extracted_nets" in spec:
                decl = _validated(f"{prefix}measurements[{index}]", prefix, spec)
                found[decl.name] = decl
    return NONE if not found else NetMaps(declarations=found)


def load(testbench_path: str, request: Mapping[str, Any]) -> NetMaps:
    """A testbench request's declarations, validated from the request and
    resolved against the testbench's own DUT instances; :data:`NONE` when it
    declares none, and unresolved when the testbench cannot be read."""
    maps = declarations(request)
    if not maps.declarations:
        return maps
    return maps.resolve(*_testbench_context(testbench_path, request))


def _testbench_context(
    testbench_path: str, request: Mapping[str, Any]
) -> tuple[str | None, frozenset[str]]:
    """The testbench body text and the case-folded names of the circuits its
    DUT file declares, or ``(None, empty)`` when either cannot be resolved,
    which defers to the check that reports the unreadable testbench."""
    from .pex import (
        _expand_reference_includes,
        _resolve_testbench_body,
        _subckt_interfaces,
    )

    try:
        body_path, dut_path = _resolve_testbench_body(testbench_path, request)
    except PexError:
        return None, frozenset()
    dut = _expand_reference_includes(read_text(dut_path) or "", dut_path)
    return read_text(body_path), frozenset(
        _subckt_interfaces(dut, file_scope_only=True)
    )


def plan_legs(
    net_maps: Sequence[NetMaps],
    extracted_netlist: str | None,
    device_only_netlist: str | None,
) -> list[NetMaps]:
    """Bind every testbench's declarations to the netlists its extracted
    legs read. No netlist is read, and the plans come back unchanged, unless
    some testbench declares a map."""
    if not any(maps.declarations for maps in net_maps):
        return list(net_maps)
    names = {
        "extracted": netlist_names(extracted_netlist) if extracted_netlist else None,
        "device-only": netlist_names(device_only_netlist)
        if device_only_netlist
        else None,
    }
    return [maps.plan(names) for maps in net_maps]


def _groups(request: dict[str, Any]) -> Iterator[tuple[dict[str, Any], str]]:
    """Each measurement container of ``request`` -- ``analysis_steps[]``
    first, then the request itself -- with the prefix ``klt sim`` gives its
    reported names (``<step>.``)."""
    steps = request.get("analysis_steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict):
                yield step, f"{step.get('name')}."
    yield request, ""


def _validated(where: str, prefix: str, spec: Mapping[str, Any]) -> Declaration:
    """One declared measurement's :class:`Declaration`, or :class:`PexError`.
    Every message names the measurement as ``klt sim`` reports it."""
    name = spec.get("name")
    if not isinstance(name, str) or not name:
        raise PexError(
            f"measurement {name!r} ({where}.extracted_nets): the measurement "
            "needs a name"
        )
    label = f"measurement {(prefix + name)!r} ({where}.extracted_nets)"
    if "sides" in spec:
        raise PexError(
            f"{label}: a measurement cannot declare both 'sides' and "
            "'extracted_nets' -- 'sides' leaves it off the extracted legs, "
            "where a net map applies. Keep one"
        )
    if spec.get("intermediate"):
        raise PexError(
            f"{label}: an 'intermediate' expression cannot declare "
            "'extracted_nets' -- it is never reported, so a mapped net missing "
            "from the extracted netlist would have no row to error. Reference "
            "the DUT node in a reported measurement and declare the map there"
        )
    nets = spec["extracted_nets"]
    _require_mapping(label, nets)
    field = next((key for key in _FIELDS if isinstance(spec.get(key), str)), None)
    if field is None:
        raise PexError(
            f"{label}: only a 'spice' card or an 'expr' expression names a DUT "
            "node as text a net map can rewrite, and the measurement declares "
            "neither"
        )
    return Declaration(
        where=where,
        name=f"{prefix}{name}",
        field=field,
        original=spec[field],
        mapping=dict(nets),
    )


def _require_mapping(label: str, nets: Any) -> None:
    """Refuse an ``extracted_nets`` value that is not a non-empty object of
    ``{"<schematic net>": "<extracted net name>"}`` strings, an anonymous
    target (unstable from one extraction to the next) and a key named twice
    under names ngspice compares case-insensitively."""
    if not isinstance(nets, dict) or not nets:
        raise PexError(
            label
            + ": 'extracted_nets' must be a non-empty object of "
            + '{"<schematic net>": "<extracted net name>"} entries'
        )
    seen: set[str] = set()
    for key, target in nets.items():
        if not _is_entry(key, target):
            raise PexError(
                f"{label}: 'extracted_nets' entries must be two non-empty strings "
                'without whitespace, {"<schematic net>": "<extracted net name>"}; '
                f"got {key!r}: {target!r}"
            )
        if target.startswith(("$", "\\$")):
            raise PexError(
                f"{label}: 'extracted_nets' maps {key!r} to {target!r}, an "
                "anonymous net name. Extraction synthesizes '$N' per run, so it "
                "does not survive to the next extraction. Observe the net on the "
                'schematic side instead ("sides": "schematic"), or give the net '
                "a pin label and declare that label in --pins, so it becomes a "
                "pin the schematic DUT can declare as well"
            )
        if key.casefold() in seen:
            raise PexError(
                f"{label}: 'extracted_nets' names {key!r} twice; ngspice compares "
                "net names case-insensitively, so both entries would apply to "
                "the same node"
            )
        seen.add(key.casefold())


def _is_entry(key: Any, target: Any) -> bool:
    """Whether one ``extracted_nets`` entry is a well-formed pair of names:
    two non-empty strings, neither holding whitespace."""
    if not isinstance(key, str) or not isinstance(target, str):
        return False
    return (
        bool(key) and bool(target) and not any(char.isspace() for char in key + target)
    )


def _leg_specs(
    specs: Any,
    prefix: str,
    declarations: Mapping[str, Declaration],
    left_out: Mapping[str, tuple[str, ...]],
) -> list[Any] | None:
    """``specs`` as a leg receives them -- mapped texts rewritten, left-out
    measurements removed -- or ``None`` when the leg runs them unchanged."""
    if not isinstance(specs, list):
        return None
    kept: list[Any] = []
    touched = False
    for spec in specs:
        decl = (
            declarations.get(f"{prefix}{spec.get('name')}")
            if isinstance(spec, dict)
            else None
        )
        if decl is None:
            kept.append(spec)
            continue
        touched = True
        if decl.name not in left_out:
            kept.append({**spec, decl.field: decl.rewritten})
    return kept if touched else None

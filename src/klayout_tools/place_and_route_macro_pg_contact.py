"""Does any wiring of its net touch each hard-macro supply pin? (issue #11122)

pdngen can end a PDN run successfully with a macro ``USE POWER``/``USE
GROUND`` pin that no metal reaches, so this is measured on the DEF the run
wrote. A pin is *touched* when a routed or special-net shape of its own net,
via pads included, overlaps or abuts one of its LEF ``PORT`` shapes on the same
layer.

KLayout's LEF/DEF reader supplies the geometry (via masters, placement
orientations, ``ORIGIN``). It ignores a macro's ``FOREIGN`` statement, so the
pins sit at the DEF placement, unshifted by its point. The reader does not say
which net a via belongs to, so each net is read from its own reduced DEF: the
via definitions, the macro placements and that net's wiring.

A check that cannot be made is ``"unmeasured"`` with a reason, never an empty
list of untouched pins.
"""

from __future__ import annotations

import os
import re
import tempfile
from typing import Any

from ._c_stdout import native_stdout_to_stderr

#: Layout property keys the reader is told to store names under.
_NET_KEY, _PIN_KEY, _INSTANCE_KEY = 1, 2, 3
_PIN_SUFFIX = ".PIN"
_HEADER_RE = re.compile(
    r"^\s*(?:VERSION|DIVIDERCHAR|BUSBITCHARS|DESIGN|UNITS|DIEAREA)\b[^;]*;", re.M
)
_UNITS_RE = re.compile(r"\bUNITS\s+DISTANCE\s+MICRONS\s+(\d+)\s*;")
_END_DESIGN_RE = re.compile(r"^[ \t]*END[ \t]+DESIGN\b", re.M)


class _Unmeasured(Exception):
    """The DEF does not support the check; the message says why."""


def _unescape(name: str) -> str:
    return name.replace("\\", "")


def _records(text: str, section: str) -> list[list[str]]:
    """The token lists of one DEF section's ``- name ... ;`` records; ``[]`` for
    an absent section. A truncated, miscounted or malformed section is
    unmeasurable."""
    head = re.search(rf"^\s*{section}\s+(\d+)\s*;", text, re.M)
    if head is None:
        return []
    end = re.compile(rf"^\s*END\s+{section}\s*$", re.M).search(text, head.end())
    if end is None:
        raise _Unmeasured(f"the DEF's {section} section has no END")
    records: list[list[str]] = []
    record: list[str] = []
    for token in text[head.end() : end.start()].split():
        record.append(token)
        if token == ";":
            if len(record) < 3 or record[0] != "-":
                raise _Unmeasured(f"the DEF's {section} section has a malformed record")
            records.append(record)
            record = []
    if record or len(records) != int(head.group(1)):
        raise _Unmeasured(f"the DEF's {section} section is incomplete")
    return records


def _split_connections(record: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """A net record as its ``(component, pin)`` list and the record without
    that list."""
    connections: list[tuple[str, str]] = []
    index = 2
    while index + 2 < len(record) and record[index] == "(":
        connections.append((_unescape(record[index + 1]), _unescape(record[index + 2])))
        index = record.index(")", index) + 1
    return connections, record[:2] + record[index:]


class _Def:
    """The parts of a DEF the check needs: macro placements, each net's wiring
    records, and which net every macro pin is on."""

    def __init__(self, text: str, instances: set[str]) -> None:
        # The reduced DEFs get their own terminator, so check the original's.
        if _END_DESIGN_RE.search(text) is None:
            raise _Unmeasured("the DEF has no END DESIGN, so it may be truncated")
        units = _UNITS_RE.search(text)
        if units is None or int(units.group(1)) == 0:
            raise _Unmeasured("the DEF declares no usable UNITS DISTANCE MICRONS")
        self.dbu_um = 1.0 / int(units.group(1))
        self.header = "\n".join(m.group(0) for m in _HEADER_RE.finditer(text))
        self.definitions = [
            _section(name, _records(text, name)) for name in ("VIAS", "NONDEFAULTRULES")
        ]
        components = [
            record
            for record in _records(text, "COMPONENTS")
            if _unescape(record[1]) in instances
        ]
        absent = instances - {_unescape(record[1]) for record in components}
        if absent:
            raise _Unmeasured(
                f"the DEF places no component named {', '.join(sorted(absent))}"
            )
        self.components = _section("COMPONENTS", components)
        #: ``{net: {section: [record]}}`` with the connection lists removed.
        self.wiring: dict[str, dict[str, list[list[str]]]] = {}
        #: ``{(component or "*", pin): net}``.
        self.connections: dict[tuple[str, str], str] = {}
        for section in ("SPECIALNETS", "NETS"):
            for record in _records(text, section):
                net = _unescape(record[1])
                connections, stripped = _split_connections(record)
                for connection in connections:
                    self.connections[connection] = net
                self.wiring.setdefault(net, {}).setdefault(section, []).append(stripped)

    def net_of(self, instance: str, pin: str) -> str | None:
        return self.connections.get((instance, pin)) or self.connections.get(("*", pin))

    def reduced(self, net: str | None) -> str:
        """A DEF holding the macro placements and ``net``'s wiring only."""
        wiring = self.wiring.get(net or "", {})
        return "\n".join(
            [
                self.header,
                *self.definitions,
                self.components,
                *(_section(name, records) for name, records in wiring.items()),
                "END DESIGN",
                "",
            ]
        )


def _section(name: str, records: list[list[str]]) -> str:
    if not records:
        return ""
    body = "\n".join(" ".join(record) for record in records)
    return f"{name} {len(records)} ;\n{body}\nEND {name}"


def _read(text: str, lef_files: list[str], dbu_um: float) -> Any:
    import klayout.db as kdb

    opts = kdb.LoadLayoutOptions()
    config = opts.lefdef_config
    config.lef_files = lef_files
    config.read_lef_with_def = False
    config.dbu = dbu_um
    config.net_property_name = _NET_KEY
    config.pin_property_name = _PIN_KEY
    config.instance_property_name = _INSTANCE_KEY
    config.macro_resolution_mode = 1
    layout = kdb.Layout()
    with tempfile.TemporaryDirectory(prefix="klt-pg-contact-") as tmp:
        path = os.path.join(tmp, "net.def")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        with native_stdout_to_stderr():
            layout.read(path, opts)
    return layout


def _pin_shapes(layout: Any) -> dict[tuple[str, str], list[tuple[str, Any]]]:
    """``{(instance, pin): [(layer, region)]}`` for the placed macro pins."""
    import klayout.db as kdb

    shapes: dict[tuple[str, str], list[tuple[str, Any]]] = {}
    for instance in layout.top_cell().each_inst():
        name = instance.property(_INSTANCE_KEY)
        if name is None:
            continue
        for index in layout.layer_indexes():
            layer = layout.get_info(index).name
            if not layer.endswith(_PIN_SUFFIX):
                continue
            for shape in instance.cell.shapes(index).each():
                pin = shape.property(_PIN_KEY)
                if pin is None or shape.is_text():
                    continue
                region = kdb.Region(shape.polygon.transformed(instance.trans))
                key = (_unescape(str(name)), _unescape(str(pin)))
                shapes.setdefault(key, []).append((layer[: -len(_PIN_SUFFIX)], region))
    return shapes


def _metal(layout: Any) -> dict[str, Any]:
    """The net's wire and via-pad geometry, per layer."""
    import klayout.db as kdb

    top = layout.top_cell()
    return {
        layout.get_info(index).name: kdb.Region(top.begin_shapes_rec(index))
        for index in layout.layer_indexes()
    }


def _touches(pin: Any, metal: Any) -> bool:
    """Overlap or a shared edge. Nudging the pin along one axis at a time
    leaves a corner-to-corner meeting untouched."""
    return any(
        not (pin.moved(x, y) & metal).is_empty()
        for x, y in ((1, 0), (-1, 0), (0, 1), (0, -1))
    )


def _untouched(
    text: str, lef_files: list[str], pins: list[tuple[str, str]]
) -> list[dict[str, Any]]:
    design = _Def(text, {instance for instance, _ in pins})
    by_net: dict[str | None, list[tuple[str, str]]] = {}
    for instance, pin in pins:
        by_net.setdefault(design.net_of(instance, pin), []).append((instance, pin))
    found: dict[tuple[str, str], str | None] = {}
    for net, members in by_net.items():
        if net is None:
            found.update(dict.fromkeys(members, None))
            continue
        layout = _read(design.reduced(net), lef_files, design.dbu_um)
        shapes, metal = _pin_shapes(layout), _metal(layout)
        resolved = {instance for instance, _ in shapes}
        for member in members:
            if member[0] not in resolved:
                raise _Unmeasured(
                    f"the LEF reader resolved no pin geometry for instance {member[0]}"
                )
            if not any(
                layer in metal and _touches(region, metal[layer])
                for layer, region in shapes.get(member, [])
            ):
                found[member] = net
    return [
        {"instance": instance, "pin": pin, "net": found[instance, pin]}
        for instance, pin in pins
        if (instance, pin) in found
    ]


def contact_report(
    def_path: str | None, tech_lef: str, macros: list[dict[str, Any]]
) -> dict[str, Any]:
    """``{status, reason, untouched}`` for every supply pin of ``macros``.

    ``untouched`` lists ``{instance, pin, net}`` (``net`` ``null`` for a pin on
    no net) and is ``null`` exactly when ``status`` is ``"unmeasured"``.
    """
    pins = [
        (_unescape(macro["instance"]), pin)
        for macro in macros
        for pin in macro["power_ground_pins"]
    ]
    untouched: list[dict[str, Any]] | None = []
    reason = None
    if pins:
        try:
            if def_path is None:
                raise _Unmeasured("no DEF is written at this stage")
            with open(def_path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
            lef_files = list(dict.fromkeys([tech_lef, *(m["lef"] for m in macros)]))
            # KLayout's reader skips a LEF it cannot open, without an error.
            for path in lef_files:
                if not os.path.isfile(path):
                    raise _Unmeasured(f"no LEF file at {path}")
            untouched = _untouched(text, lef_files, pins)
        # RuntimeError: KLayout's reader rejecting a LEF or the reduced DEF.
        except (_Unmeasured, OSError, RuntimeError, ValueError) as exc:
            untouched, reason = None, str(exc)
    # Report the request's own spelling of each instance name.
    spelled = {_unescape(m["instance"]): m["instance"] for m in macros}
    for entry in untouched or []:
        entry["instance"] = spelled[entry["instance"]]
    return {
        "status": "unmeasured" if reason else "measured",
        "reason": reason,
        "untouched": untouched,
    }

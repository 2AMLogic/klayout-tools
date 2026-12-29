"""Pin metadata and bus member names for pre-placement verification."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from .liberty_parse import Group, LibertyParseError, bus_bit_indices, parse_liberty
from .synthesize_abc_stages import SynthesizeError


@dataclass
class _CellPins:
    pins: dict[str, tuple[str, str]] = field(default_factory=dict)
    buses: dict[str, tuple[str, ...]] = field(default_factory=dict)
    sta_names: dict[str, str] = field(default_factory=dict)  # Liberty -> OpenSTA
    liberty_names: dict[str, str] = field(default_factory=dict)  # OpenSTA -> Liberty


def _pin_info(group: Group, default: tuple[str, str] = ("", "")) -> tuple[str, str]:
    return (
        group.attributes.get("direction", default[0]),
        "".join(group.attributes.get("function", default[1]).split()),
    )


#: Liberty's default ``bus_naming_style``.
_DEFAULT_BUS_STYLE = "%s[%d]"
#: The literal text before ``%s``, between ``%s`` and ``%d``, and after ``%d``.
_BUS_STYLE = re.compile(r"([^%]*)%s([^%]*)%d([^%]*)")


def _bus_style(tree: Group, cell: str) -> tuple[str, str, str]:
    """``(head, separator, tail)``, which name bit ``i`` of bus ``b`` as
    ``head + b + separator + i + tail``; the library's style, else the default."""
    style = tree.attributes.get("bus_naming_style", _DEFAULT_BUS_STYLE)
    match = _BUS_STYLE.fullmatch(style)
    if match is None:
        raise SynthesizeError(
            f"cannot read bus_naming_style '{style}' (needed for the buses of "
            f"cell '{cell}'): expected '%s' then '%d' with optional literal "
            f"text around them, like '{_DEFAULT_BUS_STYLE}'"
        )
    return match[1], match[2], match[3]


def _read_bus(
    bus: Group, types: dict[str, Group], style: tuple[str, str, str], data: _CellPins
) -> None:
    name = bus.args[0]
    head, separator, tail = style
    indices = bus_bit_indices(types.get(bus.attributes.get("bus_type", "")))
    members = {
        index: f"{head}{name}{separator}{index}{tail}" for index in indices or ()
    }
    # The pinned OpenSTA LibertyReader::readBusStyle accepts only %sX%dY
    # with single-byte delimiters. Other valid templates keep its default [].
    if head or len(separator.encode()) != 1 or len(tail.encode()) != 1:
        for index, member in members.items():
            sta_name = f"{name}[{index}]"
            data.sta_names[member] = sta_name
            data.liberty_names[sta_name] = member
    data.buses[name] = tuple(members.values())
    info = _pin_info(bus)
    data.pins.update(dict.fromkeys(members.values(), info))

    prefix = re.escape(head + name + separator)
    suffix = re.escape(tail)
    for pin in bus.children("pin"):
        for selector in pin.args:
            if selector in data.pins:
                data.pins[selector] = _pin_info(pin, data.pins[selector])
            elif match := re.fullmatch(rf"{prefix}(-?\d+):(-?\d+){suffix}", selector):
                low, high = sorted((int(match[1]), int(match[2])))
                for index, member in members.items():
                    if low <= index <= high:
                        data.pins[member] = _pin_info(pin, data.pins[member])


class Library:
    """Pin directions and output functions of the request's Liberty cells.

    ``declared`` gives ``{cell: {port: direction}}`` for the macros that only a
    Verilog declaration describes; Liberty wins where both name a pin.
    """

    def __init__(
        self,
        paths: list[str],
        declared: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        self._declared = declared or {}
        self._cells: dict[str, tuple[Group, Group]] = {}
        self._pin_data: dict[str, _CellPins] = {}
        for path in paths:
            try:
                tree = parse_liberty(path)
            except LibertyParseError as exc:
                raise SynthesizeError(f"cannot read Liberty '{path}': {exc}") from exc
            for cell in tree.children("cell"):
                self._cells.setdefault(cell.args[0], (tree, cell))

    def _cell_pins(self, cell: str) -> _CellPins:
        if cell not in self._pin_data:
            data = _CellPins()
            if definition := self._cells.get(cell):
                tree, group = definition
                types = {spec.args[0]: spec for spec in tree.children("type")}
                types.update({spec.args[0]: spec for spec in group.children("type")})
                # Only a cell with buses depends on the style, so a library whose
                # style is unreadable still serves the cells that have none.
                if buses := group.children("bus"):
                    style = _bus_style(tree, cell)
                    for bus in buses:
                        _read_bus(bus, types, style, data)
                data.pins.update(
                    {pin.args[0]: _pin_info(pin) for pin in group.children("pin")}
                )
            self._pin_data[cell] = data
        return self._pin_data[cell]

    def pins(self, cell: str) -> dict[str, tuple[str, str]]:
        """``{pin: (direction, function)}``; empty for a cell no Liberty names."""
        return self._cell_pins(cell).pins

    def direction(self, cell: str, pin: str) -> str:
        """Liberty's, else the macro declaration's; empty when neither says."""
        if info := self.pins(cell).get(pin):
            return info[0]
        # A declared bus is compared bit by bit, as ``port#bit``.
        ports = self._declared.get(cell, {})
        return ports.get(pin) or ports.get(pin.rpartition("#")[0], "")

    def bus_pins(self, cell: str, bus: str) -> tuple[str, ...] | None:
        """Names in connection order, or ``None`` for an undeclared bus."""
        return self._cell_pins(cell).buses.get(bus)

    def grouped_pin_name(self, cell: str, member: str) -> str:
        """OpenSTA spelling when the Verilog export groups this Liberty member."""
        return self._cell_pins(cell).sta_names.get(member, member)

    def liberty_pin_name(self, cell: str, port: str) -> str:
        """Liberty member connected by an explicitly named Verilog port."""
        data = self._cell_pins(cell)
        return port if port in data.pins else data.liberty_names.get(port, port)

    def is_output(self, cell: str, pin: str) -> bool:
        return self.pins(cell).get(pin, ("", ""))[0] == "output"

    def is_input(self, cell: str, pin: str) -> bool:
        return self.pins(cell).get(pin, ("", ""))[0] == "input"

    def buffer_pins(self, cell: str) -> tuple[str, str] | None:
        """``(input, output)`` when ``cell`` is a single-input buffer."""
        pins = self.pins(cell)
        inputs = [pin for pin, (kind, _) in pins.items() if kind == "input"]
        outputs = [pin for pin, (kind, _) in pins.items() if kind == "output"]
        if len(inputs) != 1 or len(outputs) != 1:
            return None
        if pins[outputs[0]][1].strip("()") != inputs[0]:
            return None
        return inputs[0], outputs[0]

    def describes_outputs(self, cell: str) -> bool:
        """Whether Liberty gives every output of ``cell`` a function. Without
        one (a hard macro) equal pins say nothing about what it computes."""
        functions = [
            function
            for kind, function in self.pins(cell).values()
            if kind in ("output", "inout")
        ]
        return bool(functions) and all(functions)

    def same_function(self, old: str, new: str) -> bool:
        """Whether ``new`` has ``old``'s pins, directions and output functions."""
        pins = self.pins(old)
        return bool(pins) and pins == self.pins(new)

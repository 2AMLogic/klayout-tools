"""The shared record walk against real xschem (issue #10588).

Each row of ``ROWS`` is a schematic with ordinary and malformed records.
For every row, xschem's own account of the sheet -- which resistors it
netlisted, and how many records it reported dropping -- must agree with what
:func:`klayout_tools.netlist_schematic_records.records` says it read: a
resistor is netlisted exactly when the walk starts a complete instance record
at its ``C`` tag, and each dropped-record warning on stderr belongs to a
walked record whose fields ran out. Skips where xschem or its stock
``devices/`` library is not installed.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test modules)

from __future__ import annotations

import re

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools.netlist import run_netlist
from klayout_tools.netlist_dropped_instances import _DROPPED_INSTANCE_WARNING
from klayout_tools.netlist_dropped_wires import _DROPPED_WIRE_WARNING
from klayout_tools.netlist_schematic_records import records
from test_netlist_dropped_wires import _THREE_FIELDS
from test_netlist_record_braces import BARE, HEADER, R1, R2, _schematic
from test_netlist_short_records import LINE, _embedded
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)

#: The layer count the rc file configures, and so the one the walk uses.
LAYERS = 18
_INSTANCE = "C {devices/res.sym} 0 0 {name=R1 value=1k m=1}"
_EMPTY = "C {} 0 0 0 0 {name=X1}"
_BARE_C = "C\n{devices/res.sym} 0 0 0 0 {name=R1 value=1k m=1}"

#: The text after ``HEADER`` of each sheet.
ROWS = {
    "ordinary": f"{R1}\n{R2}\n",
    "short-wire-on-its-own-line": f"{_THREE_FIELDS}\n{R1}\n{R2}\n",
    "short-wire-taking-the-next-line": f"N 0 30 100\n{R1}\n{R2}\n",
    "short-instance": f"{_INSTANCE}\n{R2}\n",
    "bare-wire": f"{BARE}\n{R1}\n{R2}\n",
    "empty-reference": f"{_EMPTY}\n{R1}\n{R2}\n",
    "bare-c-tag": f"{_BARE_C}\n{R2}\n",
    "after-a-multiline-text": (
        f"T {{a\nb}} 0 0 0 0 0.4 0.4 {{}}\n{_THREE_FIELDS}\n{R1}\n{R2}\n"
    ),
    # xschem drops each carriage return before it looks at the character.
    "after-a-backslash-before-a-cr": (
        f"T {{a\\\r}}b}} 0 0 0 0 0.4 0.4 {{}}\n{_THREE_FIELDS}\n{R1}\n{R2}\n"
    ),
    "cr-only-line-endings": f"{_THREE_FIELDS}\r{_INSTANCE}\r{_EMPTY}\r{R2}\r",
    "crlf-line-endings": f"{_THREE_FIELDS}\r\n{_INSTANCE}\r\n{_EMPTY}\r\n{R2}\r\n",
    "after-an-out-of-range-layer": (
        f"L 9999 0 0 10 0 {{}}\n{_THREE_FIELDS}\n{_INSTANCE}\n{R1}\n{R2}\n"
    ),
    "short-line-taking-the-next-line": f"{LINE}\n{R1}\n{R2}\n",
    "after-an-embedded-symbol": _embedded()
    + f"{_THREE_FIELDS}\n{_INSTANCE}\n{R1}\n{R2}\n",
    # The short record in the definition takes the ``]`` with it, so the
    # sheet's records are read as the symbol's.
    "short-record-inside-an-embedded-symbol": (
        _embedded(f"{LINE}\n") + f"{_THREE_FIELDS}\n{_INSTANCE}\n{R1}\n{R2}\n"
    ),
}


@pytest.fixture
def rcfile(tmp_path, stock_library) -> str:
    """An rc file with the stock library and a known layer count. Skips where
    xschem or its stock devices are missing."""
    if not (stock_library / "devices" / "res.sym").is_file():
        pytest.skip("this xschem install lacks devices/res.sym")
    path = tmp_path / "rc"
    path.write_text(
        f"set XSCHEM_LIBRARY_PATH {{{tmp_path}:{stock_library}}}\n"
        f"set cadlayers {LAYERS}\n",
        encoding="utf-8",
    )
    return str(path)


@pytest.fixture
def ungated(monkeypatch) -> None:
    """Run as ``klt netlist`` did before the gates that read the schematics."""
    for gate in (
        "check_no_dropped_wire",
        "check_no_dropped_instance",
        "check_no_short_record",
        "check_no_record_without_braces",
        "check_no_empty_symbol_reference",
    ):
        monkeypatch.setattr(netlist_module, gate, lambda *args: None)


def _walked(data: bytes) -> list:
    return [record for record in records(data, LAYERS) if not record.embedded]


def _predicted(records_of_sheet: list, data: bytes) -> tuple[set[str], int, int]:
    """The resistors the walk keeps, and the records xschem drops with a
    warning: instances and wires whose fields ran out."""
    kept = set()
    instances = wires = 0
    for record in records_of_sheet:
        reader, kind = record.reader, record.tag.group()
        if reader.failure is not None:
            instances += kind == b"C"
            wires += kind == b"N"
        elif kind == b"C" and not reader.empty_reference:
            kept.update(
                name.decode()
                for name in re.findall(
                    rb"\{name=(R\d) ", data[record.tag.start() : record.resume]
                )
            )
    return kept, instances, wires


def _reports(stderr: str, warning: str) -> int:
    return sum(line.removesuffix("\r").endswith(warning) for line in stderr.split("\n"))


@pytest.mark.parametrize("row", ROWS.values(), ids=ROWS.keys())
def test_xschem_loads_and_warns_as_the_walk_says(tmp_path, rcfile, ungated, row):
    data = (HEADER + row).encode()
    output = tmp_path / "block.spice"

    payload = run_netlist(
        _schematic(tmp_path, HEADER + row), str(output), rcfile=rcfile
    )

    kept, instances, wires = _predicted(_walked(data), data)
    cards = [
        line
        for line in output.read_text(encoding="utf-8").splitlines()
        if line[:1] == "R"
    ]
    stderr = payload["diagnostics"]["stderr"]
    assert {card.split()[0] for card in cards} == kept
    assert _reports(stderr, _DROPPED_INSTANCE_WARNING) == instances
    assert _reports(stderr, _DROPPED_WIRE_WARNING) == wires

"""Liberty builders and stubbed-run helpers shared by the macro Liberty
pre-flight tests (``test_place_and_route_macro_lib*.py``)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from klayout_tools import place_and_route_macro_lib as macro_lib

_TT, _SS = "tt_025C_1v80", "ss_100C_1v60"
_ALL = ("cell_rise", "cell_fall", "rise_transition", "fall_transition")
_SRAM = "sky130_sram_1kbyte_1rw1r_32x256_8"


def _table(kind: str) -> str:
    return (
        f"        {kind}() {{\n"
        '          index_1("0.01, 0.10");\n'
        '          index_2("0.01, 0.10");\n'
        '          values("0.01, 0.02", "0.03, 0.04");\n'
        "        }\n"
    )


def _timing(tables, *, related: str = "A", timing_type: str = "combinational") -> str:
    return (
        "      timing () {\n"
        f'        related_pin : "{related}";\n'
        f"        timing_type : {timing_type};\n"
        + "".join(_table(kind) for kind in tables)
        + "      }\n"
    )


def _pin(name: str, direction: str, *groups: str) -> str:
    return (
        f"    pin ({name}) {{\n      direction : {direction};\n"
        + "".join(groups)
        + "    }\n"
    )


def _lib(path: Path, *pins: str, cell: str = "analog_block") -> Path:
    path.write_text(
        f"library ({cell}) {{\n"
        "  delay_model : table_lookup;\n"
        '  time_unit : "1ns";\n'
        f"  cell ({cell}) {{\n"
        "    area : 25.0;\n" + "".join(pins) + "  }\n"
        "}\n",
        encoding="utf-8",
    )
    return path


def _one_arc_lib(path: Path, tables, cell: str = "analog_block") -> Path:
    """A macro with one input `A` and one output `Z` whose `A -> Z` arc
    states exactly ``tables``."""
    return _lib(
        path,
        _pin("A", "input"),
        _pin("Z", "output", _timing(tables)),
        cell=cell,
    )


def _group(kind: str, name: str, attrs: dict[str, str], *body: str) -> str:
    """A ``kind (name) { ... }`` group directly under the cell, ``attrs`` as
    ``name : value ;`` lines and ``body`` the text of its subgroups."""
    return (
        f"    {kind} ({name}) {{\n"
        + "".join(f"      {key} : {value};\n" for key, value in attrs.items())
        + "".join(body)
        + "    }\n"
    )


def _member(name: str, direction: str | None, *groups: str) -> str:
    """A ``pin`` group inside a bus or bundle; no ``direction`` line when
    ``direction`` is ``None``, so it takes the group's."""
    attrs = {} if direction is None else {"direction": direction}
    return _group("pin", name, attrs, *groups)


def _bus(name: str, direction: str, *body: str) -> str:
    return _group("bus", name, {"bus_type": "data", "direction": direction}, *body)


#: A `bus` declares a `bus_type`; a `bundle` its member pins.
_GROUPS = [("bus", {"bus_type": "data"}), ("bundle", {"pins": '"D0, D1"'})]


def _sram_lib(path: Path, *dout_tables, cell: str = _SRAM) -> Path:
    """The sky130 ``_SRAM`` macro's shape, inline: ``clk0`` and the ``addr0``
    input bus, then one output bus per ``dout_tables`` entry (``dout0``,
    ``dout1``, ...), each with ``direction`` on the ``bus`` and the ``clk0``
    falling-edge arc on the inner ``pin(dout<n>[31:0])``, which states no
    ``direction`` and exactly those tables."""
    outputs = "".join(
        _bus(
            f"dout{i}",
            "output",
            _member(
                f"dout{i}[31:0]",
                None,
                _timing(tables, related="clk0", timing_type="falling_edge"),
            ),
        )
        for i, tables in enumerate(dout_tables)
    )
    return _lib(
        path,
        _pin("clk0", "input"),
        _bus("addr0", "input", _member("addr0[7:0]", None)),
        outputs,
        cell=cell,
    )


def _check(*paths) -> None:
    macro_lib.check_output_transition_tables([str(path) for path in paths])


def _output_dir(request_path: str) -> Path:
    return Path(os.path.dirname(request_path)) / ".klt" / "place-and-route"


def _request_macro(cell: str, lib: dict | None, *, y: float = 20.0) -> dict:
    return {
        "instance": f"u_{cell}",
        "lef": f"{cell}.lef",
        "x_um": 10.0,
        "y_um": y,
        "lib": lib,
    }


def _record_launched_scripts(monkeypatch) -> list[str]:
    """Wrap the stubbed engine so every script it is asked to run is kept."""
    inner = subprocess.run
    launched: list[str] = []

    def recording(cmd, **kwargs):
        launched.append(os.path.basename(cmd[-1]))
        return inner(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    return launched

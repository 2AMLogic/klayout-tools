"""A layout label holding a line break no longer forges a ``probe`` row in the
``klt extract`` text report (issue #10839).

``--probe`` printed the probe's ``name`` and the ``net`` it found raw, and so
did the other rows that print a name a layout carries: the top cell, a
resistance path's endpoints, nodes and reason, a parasitics block's net, a
matched group, a subcircuit's cell and pins, a hierarchy cell's pins, a DEF
pin, an LVS rename and every ``warnings:`` entry. A label holding a line
break added a line that read as a real result -- a gate on a net it is not
connected to -- and an escape code reached the terminal. Each name now goes
through :func:`cli._stdout_encoding.escaped` on its own. Ordinary names, the
JSON report and the exit status do not change.

The first tests run real extractions, on a planar and on a FinFET deck; the
rest drive ``_print_text`` with report dictionaries, as ``test_extract_text``
does.

``_RAW`` is a hostile name as a report may carry it: ESC, CR, LF, BEL, BS,
NUL (C0), DEL and a C1 CSI, each between printable characters. ``_SHOWN`` is
the same value as the text report shows it, on one line. GDS ends a label at
a NUL, so the extractions label the gate ``_FORGED`` instead: a line break,
then a second ``probe`` row that puts the same gate on ``VDD``, and an ESC.
"""

from __future__ import annotations

import copy
import json
import unicodedata
from collections.abc import Callable
from typing import NamedTuple

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.cli.extract_text import _print_text
from test_asap7_finfet import GATE_PIN, _draw_device
from test_extract import _make_inverter_layout
from test_extract_text import _base_report, _parasitics

_RAW = "nA\x1b[31mB\rC\nD\x07E\x08F\x00G\x7fH\x9bI"
_SHOWN = "nA\\x1b[31mB\\rC\\nD\\x07E\\x08F\\x00G\\x7fH\\x9bI"

#: The gate label of each extraction's hostile run, and the ``probes[].net``
#: it names: the report spells a net as the written netlist does, ``|`` for
#: the comma KLayout joins two labels with and ``_`` for a dot.
_FORGED = {
    "sky130": (
        "A\nprobe gate: poly (1.0, 1.0) -> VDD\x1b[31m",
        "A|A\nprobe gate: poly (1_0| 1_0) -> VDD\x1b[31m",
    ),
    "asap7": (
        "G\nprobe gate: poly (0.081, 0.0375) -> VDD\x1b[31m",
        "G\nprobe gate: poly (0_081| 0_0375) -> VDD\x1b[31m",
    ),
}

#: The gate label of each extraction's ordinary run, printable non-ASCII
#: included, and the net it names.
_CLEAN = {"sky130": ("clöck", "A|clöck"), "asap7": ("Gäté", "Gäté")}

#: A hostile ``--probe`` name -- the request's own, not the layout's -- and
#: how the text report shows it.
_PROBE_NAME = "ga\nte\x1b[31m"
_PROBE_SHOWN = "ga\\nte\\x1b[31m"


class _Deck(NamedTuple):
    """One deck: how its gate net is labelled, probed and spelled."""

    name: str
    #: A layout whose gate net carries the given label.
    layout: Callable[[str], kdb.Layout]
    #: Where the gate is probed, in micrometres as the ``--probe`` flag
    #: takes them.
    gate_xy: tuple[str, str]


def _sky130(label: str) -> kdb.Layout:
    """The synthetic sky130 inverter, ``label`` drawn beside the gate's ``A``."""
    return _make_inverter_layout(extra_a_label=label)


def _asap7(label: str) -> kdb.Layout:
    """The fixture FinFET, the gate's ``G`` label replaced by ``label``."""
    layout = _draw_device(fins=2)
    pins = layout.cell("TOP").shapes(layout.layer(*GATE_PIN))
    (gate,) = [shape.text for shape in pins.each() if shape.is_text()]
    pins.clear()
    pins.insert(kdb.Text(label, gate.x, gate.y))
    return layout


_DECKS = {
    "sky130": _Deck("sky130", _sky130, ("1.0", "1.0")),
    "asap7": _Deck("asap7", _asap7, ("0.081", "0.0375")),
}


#: Where a probe that must find nothing looks: empty space far from either
#: device.
_AWAY = ("50", "50")


def _spot(deck: _Deck, away: bool = False) -> tuple[str, str]:
    """Where to probe on poly: the deck's gate, or ``_AWAY``."""
    return _AWAY if away else deck.gate_xy


def _selector(deck: _Deck, name: str = "gate", *, away: bool = False) -> str:
    """A ``--probe`` selector: ``name`` on poly at the gate, or at empty
    space far from the device."""
    x, y = _spot(deck, away)
    return f"name={name},layer=poly,x={x},y={y}"


def _extract(
    deck: _Deck, label: str, probe: str, tmp_path, capsys, fmt: str
) -> tuple[int, object]:
    """``klt extract`` ``deck``'s layout labelled ``label``, with ``probe``:
    the exit status, and stdout -- decoded for JSON."""
    path = tmp_path / f"{deck.name}.gds"
    deck.layout(label).write(str(path))
    capsys.readouterr()
    code = main(
        [
            "extract",
            str(path),
            "--deck",
            deck.name,
            "-o",
            str(tmp_path / "out.spice"),
            "--probe",
            probe,
            "--format",
            fmt,
        ]
    )
    out = capsys.readouterr().out
    return code, json.loads(out) if fmt == "json" else out


def _probe_rows(out: str) -> list[str]:
    """Every line that reads as a ``probe`` row, split on the line breaks
    ``klt`` alone wrote."""
    return [line for line in out.split("\n") if line.startswith("probe ")]


def _assert_no_control_characters(text: str) -> None:
    """Only the line breaks ``klt`` itself wrote may remain, never a C0, DEL
    or C1 character a layout label supplied."""
    raw = [char for char in text if unicodedata.category(char) == "Cc" and char != "\n"]
    assert raw == []


#: How the text report shows each control character ``_RAW`` holds.
_ESCAPES = {
    "\x1b": "\\x1b",
    "\r": "\\r",
    "\n": "\\n",
    "\x07": "\\x07",
    "\x08": "\\x08",
    "\x00": "\\x00",
    "\x7f": "\\x7f",
    "\x9b": "\\x9b",
}


def _shown(value: str) -> str:
    """``value`` as the text report shows it, spelled out here rather than
    read from the renderer."""
    return "".join(_ESCAPES.get(char, char) for char in value)


def _probe_row(deck: _Deck, name: str, net: str, *, away: bool = False) -> str:
    """The ``probe`` row of ``name`` where ``_selector`` has it look."""
    x, y = (float(part) for part in _spot(deck, away))
    return f"probe {name}: poly ({x}, {y}) -> {net}"


@pytest.mark.parametrize("deck", list(_DECKS))
def test_a_label_forging_a_probe_row_stays_on_the_gates_own_row(deck, tmp_path, capsys):
    """The issue's case. The gate's label holds a line break, then a second
    ``probe`` row that puts the same gate on ``VDD``, and an escape code.
    The text report has the one ``probe`` row there is a probe for, with the
    label's characters as the escape ``repr`` gives them."""
    label, net = _FORGED[deck]

    code, out = _extract(
        _DECKS[deck], label, _selector(_DECKS[deck]), tmp_path, capsys, "text"
    )

    assert code == 0
    assert _probe_rows(out) == [_probe_row(_DECKS[deck], "gate", _shown(net))]
    _assert_no_control_characters(out)


@pytest.mark.parametrize("deck", list(_DECKS))
@pytest.mark.parametrize("away", [False, True], ids=["found", "not found"])
def test_a_probe_name_is_shown_escaped(deck, away, tmp_path, capsys):
    """The probe's own name comes from the request, a file a caller may not
    have written itself, and is fitted the same way -- on a row that found a
    net and on one that found none."""
    code, out = _extract(
        _DECKS[deck],
        _CLEAN[deck][0],
        _selector(_DECKS[deck], _PROBE_NAME, away=away),
        tmp_path,
        capsys,
        "text",
    )

    assert code == 0
    assert _probe_rows(out) == [
        _probe_row(
            _DECKS[deck],
            _PROBE_SHOWN,
            "not found" if away else _CLEAN[deck][1],
            away=away,
        )
    ]
    _assert_no_control_characters(out)


@pytest.mark.parametrize("deck", list(_DECKS))
def test_an_ordinary_label_prints_as_before(deck, tmp_path, capsys):
    label, net = _CLEAN[deck]

    code, out = _extract(
        _DECKS[deck], label, _selector(_DECKS[deck]), tmp_path, capsys, "text"
    )

    assert code == 0
    assert _probe_rows(out) == [_probe_row(_DECKS[deck], "gate", net)]


@pytest.mark.parametrize("deck", list(_DECKS))
def test_the_json_report_keeps_the_label_as_the_layout_spells_it(
    deck, tmp_path, capsys
):
    """``--format json`` is the contract: the report carries the label as
    the layout spells it, control characters and all, and exits 0."""
    label, net = _FORGED[deck]

    code, report = _extract(
        _DECKS[deck], label, _selector(_DECKS[deck]), tmp_path, capsys, "json"
    )

    assert code == 0
    x, y = (float(part) for part in _DECKS[deck].gate_xy)
    (gate,) = report["probes"]
    assert gate["found"] is True
    assert gate["net"] == net
    assert gate["name"] == "gate"
    assert (gate["x_um"], gate["y_um"]) == (x, y)


def _render(report: dict, capsys) -> list[str]:
    _print_text(report)
    return capsys.readouterr().out.split("\n")


def _probes(name: str) -> dict:
    """Three ``--probe`` results named ``name`` where a name is printed: one
    on a net called ``name``, one that found nothing, and one on a net with
    no name."""
    found = {
        "name": name,
        "layer": "met1",
        "x_um": 1.5,
        "y_um": 0.25,
        "found": True,
        "net": name,
        "cluster_id": 7,
    }
    missing = {
        "name": name,
        "layer": "met2",
        "x_um": 9.0,
        "y_um": 9.0,
        "found": False,
        "net": None,
        "cluster_id": None,
    }
    return {"probes": [found, missing, {**found, "name": "x", "net": None}]}


#: Every row of the report that prints a name a layout can carry, keyed by
#: the flag that prints it: the report block that carries ``name`` in each of
#: its names.
_ROWS = {
    "top": lambda name: {"top": name},
    "--probe": _probes,
    "--resistance-path": lambda name: {
        "parasitics": _parasitics(
            resistance_paths=[
                {
                    "net_id": 4,
                    "from": name,
                    "to": name,
                    "status": "ok",
                    "reason": None,
                    "resistance_ohm": 2.5,
                    "path_nodes": [name, "b"],
                },
                {
                    "net_id": 4,
                    "from": "a",
                    "to": name,
                    "status": "no_path",
                    "reason": f"no resistor path connects 'a' and {name}",
                    "resistance_ohm": None,
                    "path_nodes": [],
                },
            ]
        )
    },
    "--substrate-spreading": lambda name: {
        "parasitics": _parasitics(
            substrate_spreading={
                "net": name,
                "tap_count": 2,
                "pair_count": 1,
                "min_resistance_ohm": 1.0,
                "max_resistance_ohm": 1.0,
                "resistivity_ohm_cm": 10.0,
            }
        )
    },
    "--mom-net": lambda name: {
        "parasitics": _parasitics(
            mom_crosscheck={
                "net": name,
                "lumped_rc_capacitance_ff": 1.0,
                "mom_capacitance_ff": 2.0,
                "delta_ff": 1.0,
                "delta_pct": 50.0,
            }
        )
    },
    "--mom-rlc-net": lambda name: {
        "parasitics": _parasitics(
            mom_rlc_override={
                "net": name,
                "resistance_ohm": 1.0,
                "capacitance_ff": 2.0,
                "inductance_nh": 3.0,
            }
        )
    },
    "--matched-group": lambda name: {
        "matched_device_groups": [
            {
                "name": name,
                "instances": [name, "b"],
                "unresolved_instances": [name],
                "mismatched_fields": [{"field": "w", "values": {name: 1.0, "b": 2.0}}],
            }
        ]
    },
    "--subcircuit": lambda name: {
        "subcircuit": {
            "cell": name,
            "path": "x.spice",
            "device_count": 1,
            "net_count": 2,
            "pins": [
                {"name": name, "role": "boundary"},
                {"name": "b", "role": "parasitic"},
            ],
            "instance_line": f"XDUT {name} b {name}",
            "excluded_parasitics": {
                "r_count": 0,
                "c_count": 0,
                "l_count": 0,
                "resistance_ohm": 0.0,
                "capacitance_ff": 0.0,
            },
        }
    },
    "--hierarchical-cells": lambda name: {
        "hierarchy": {
            "cells": [
                {
                    "cell": name,
                    "placements": 2,
                    "device_count": 3,
                    "pins": [name, "b"],
                }
            ],
            "top_device_count": 4,
            "top_instance_count": 1,
        }
    },
    "--def-pins": lambda name: {
        "def_pin_promotion": {
            "promoted": 1,
            "declared": 3,
            "findings": [
                {"severity": "error", "layer": 67, "datatype": 16, "pins": [name, "b"]}
            ],
        }
    },
    "--net-names-from-lvs": lambda name: {
        "net_names_from_lvs": {
            "renamed_count": 3,
            "renamed_sample": [{"from": name, "to": name}],
            "unapplied": {"no_reference": 0, "heuristic": 1, "other_circuit": 0},
        }
    },
    "warnings": lambda name: {"warnings": [f"1 {name}", "plain"]},
}


@pytest.mark.parametrize("row", list(_ROWS))
def test_every_row_shows_a_name_escaped_on_its_own_line(row, capsys):
    """Each row prints the name as the text report shows it, on the line it
    belongs to: the report differs from the same one naming ``NAME`` only in
    that spelling, so the name adds no line and moves none."""
    hostile = _render(_base_report(**_ROWS[row](_RAW)), capsys)
    clean = _render(_base_report(**_ROWS[row]("NAME")), capsys)

    assert hostile == [line.replace("NAME", _SHOWN) for line in clean]
    _assert_no_control_characters("\n".join(hostile))


def test_the_shown_spelling_is_the_one_repr_gives(capsys):
    """``_SHOWN`` is what ``repr`` makes of ``_RAW``, between its quotes, and
    ``_shown`` spells a value the same way."""
    assert _SHOWN == repr(_RAW)[1:-1]
    assert _shown(_RAW) == _SHOWN


def test_probe_rows_are_spelled_out(capsys):
    """The ``--probe`` rows pinned outright: a found net, a probe that found
    none, and a net with no name, under a hostile probe name."""
    lines = _render(_base_report(probes=_probes(_RAW)["probes"]), capsys)

    assert [line for line in lines if line.startswith("probe ")] == [
        f"probe {_SHOWN}: met1 (1.5, 0.25) -> {_SHOWN}",
        f"probe {_SHOWN}: met2 (9.0, 9.0) -> not found",
        "probe x: met1 (1.5, 0.25) -> unnamed net (cluster_id 7)",
    ]


@pytest.mark.parametrize("row", list(_ROWS))
def test_an_ordinary_name_prints_as_it_is(row, capsys):
    """A name with nothing to escape is printed as it is, printable non-ASCII
    included; ``test_extract_text`` pins the rest of each row."""
    name = _CLEAN["sky130"][0]

    lines = _render(_base_report(**_ROWS[row](name)), capsys)

    assert any(name in line for line in lines)
    assert all("\\" not in line for line in lines if name in line)


def test_the_renderer_rewrites_nothing(capsys):
    """The renderer fits the values it prints and leaves the report as it was
    given, so the JSON contract keeps every name as the layout spells it."""
    for row in _ROWS:
        report = _base_report(**_ROWS[row](_RAW))
        before = copy.deepcopy(report)

        _render(report, capsys)

        assert report == before, row

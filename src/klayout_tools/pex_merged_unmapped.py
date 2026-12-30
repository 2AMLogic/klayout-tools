"""The terminals the merged leg leaves on the hub, and why (issue #11528):
the ``unmapped_terminals[]`` rows behind
:mod:`klayout_tools.pex_merged_terminals`, split out of it so it stays under
the 500-line ratchet.

Like the rest of the merged leg this is a **private implementation module,
not part of the public API**.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

#: Why a runset terminal stayed on the hub. ``card_mismatch`` and
#: ``child_circuit_pin`` are the writer's (it alone reads the netlist text).
NO_CURATED_TERMINAL = "no_curated_terminal"
NO_RUNSET_TERMINAL = "no_runset_terminal"
NO_RESISTANCE_REASON = "no_resistance"
DEVICE_MISMATCH = "device_mismatch"
AMBIGUOUS_DEVICE = "ambiguous_device"
CARD_MISMATCH = "card_mismatch"
CHILD_CIRCUIT_PIN = "child_circuit_pin"


def leg_resistance(terminal: Mapping[str, Any]) -> float:
    """A curated star terminal's leg R, ``0.0`` when it has none."""
    return float(terminal.get("resistance_ohm") or 0.0)


def runset_rows(
    curated_terms: Sequence[tuple[int, Mapping[str, Any]]],
    runset_terminals: Sequence[tuple[str, str]],
    mapped: set[tuple[str, str]],
    by_runset: Mapping[tuple[str, str], Sequence[Any]],
    ambiguity: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every runset terminal left on the hub, with why nothing paired.
    ``ambiguity`` says, per runset device, what it could not be told from."""
    rows = []
    for runset_terminal in runset_terminals:
        if runset_terminal in mapped:
            continue
        same = [
            terminal
            for _, terminal in curated_terms
            if terminal["terminal"].lower() == runset_terminal[1]
        ]
        if not same:
            reason = NO_CURATED_TERMINAL
        elif all(leg_resistance(terminal) <= 0.0 for terminal in same):
            reason = NO_RESISTANCE_REASON
        elif not by_runset.get(runset_terminal):
            reason = DEVICE_MISMATCH
        else:
            reason = AMBIGUOUS_DEVICE
        row: dict[str, Any] = {
            "side": "runset",
            "device": runset_terminal[0],
            "terminal": runset_terminal[1],
            "reason": reason,
            "candidates": [
                f"{terminal['device']}.{terminal['terminal']}" for terminal in same
            ],
        }
        if reason == AMBIGUOUS_DEVICE:
            row["ambiguity"] = dict(ambiguity[runset_terminal[0]])
        rows.append(row)
    return rows


def curated_rows(
    curated_terms: Sequence[tuple[int, Mapping[str, Any]]],
    runset_terminals: Sequence[tuple[str, str]],
    mapped: set[int],
    by_curated: Mapping[int, Sequence[Any]],
    ambiguity: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every curated star leg with no runset terminal to move, with why,
    and the leg R that leaves the netlist without it. ``ambiguity`` says, per
    curated device, what it could not be told from."""
    rows = []
    for index, terminal in curated_terms:
        if index in mapped or leg_resistance(terminal) <= 0.0:
            continue
        same = [
            item for item in runset_terminals if item[1] == terminal["terminal"].lower()
        ]
        if not same:
            reason = NO_RUNSET_TERMINAL
        elif not by_curated.get(index):
            reason = DEVICE_MISMATCH
        else:
            reason = AMBIGUOUS_DEVICE
        row: dict[str, Any] = {
            "side": "curated",
            "device": terminal["device"],
            "terminal": terminal["terminal"],
            "resistance_ohm": leg_resistance(terminal),
            "reason": reason,
            "candidates": [f"{device}.{name}" for device, name in same],
        }
        if reason == AMBIGUOUS_DEVICE:
            row["ambiguity"] = dict(ambiguity[terminal["device"]])
        rows.append(row)
    return rows

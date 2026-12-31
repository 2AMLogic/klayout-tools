"""Rewrite the declared-pin ties of nets written with separate pins
(issue #10720, :mod:`klayout_tools.extract_pin_split`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .extract_pin_split import SplitPins


def _split_tie(tie: Mapping[str, Any], split: SplitPins) -> list[dict[str, Any]]:
    """What is left of ``tie``: labels at one position stay tied to that pin,
    and names without a position stay tied to the first pin."""
    placed = {label for pin in split.pins for label in pin.labels}
    unplaced = [n for n in (tie["pin"], *tie["tied_pins"]) if n not in placed]
    left = []
    for pin in split.pins:
        names = [*pin.labels[1:], *(unplaced if pin is split.pins[0] else ())]
        if names:
            left.append({"net": tie["net"], "pin": pin.name, "tied_pins": names})
    return left


def retie_split_pins(
    parasitic_nets: tuple[list[dict[str, Any]], Any, Any] | None,
    pin_renames: Mapping[str, Any] | None,
    warnings: list[str],
) -> None:
    """Replace the ties of every net written with separate pins, in place, and
    correct the finding that announced them. A no-op for every other run."""
    ties = (pin_renames or {}).get("ties")
    if not ties or parasitic_nets is None or pin_renames is None:
        return
    split_at = {
        label: entry["_split_pins"]
        for entry in parasitic_nets[0]
        if "_split_pins" in entry and entry["_split_pins"].written
        for label in entry["_split_pins"].labels
    }
    kept: list[dict[str, Any]] = []
    for tie in ties:
        split = split_at.get(tie["pin"])
        if split is None:
            kept.append(tie)
            continue
        kept.extend(_split_tie(tie, split))
        message = (
            f"promoted pin net '{tie['net']}' carries 2+ declared pin names "
            f"({', '.join(split.labels)}) -- written as separate `.SUBCKT` ports "
            f"({', '.join(pin.name for pin in split.pins)}) with the extracted "
            "route resistance between them instead of a zero-ohm tie -- issue "
            "#10720"
        )
        for finding in pin_renames["findings"]:
            if finding["net"] == tie["net"] and finding["message"] in warnings:
                warnings[warnings.index(finding["message"])] = message
                finding["message"] = message
    ties[:] = kept

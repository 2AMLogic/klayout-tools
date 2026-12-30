"""``klt pex``'s fixed-width resistor model selection (issue #12224).

A sky130 schematic names a precision poly resistor by its width-specific
wrapper (``sky130_fd_pr__res_xhigh_po_1p41``); extraction writes the generic
parent (``sky130_fd_pr__res_xhigh_po``) with ``l=``/``w=``. When the schematic
DUT instantiates a wrapper and an extracted resistor of that family measures
exactly the wrapper's width, the extracted card is rewritten to call the same
wrapper, so both legs simulate one model definition.

This is a rewrite, not an equivalence between the two names, because the PDK
does not guarantee one: in sky130A's ``libs.tech/combined`` library a wrapper
only calls the generic parent with its width filled in, while in
``libs.tech/ngspice`` each wrapper is a separately fitted model. Documented in
``docs/cli/pex.md``, "Fixed-width precision poly resistors".
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ._provenance import sha256_file
from ._text import read_text as _read_text
from .pdk_models import ModelBindingError, build_device_binding_map
from .pex_device_delta import _number
from .pex_errors import PexError
from .pex_model_mismatch import _device_subckts, _reference_devices
from .pex_netlist_text import _Assignments, _device_card

#: Decimal places a width in um is compared to (the writer's own rounding).
_WIDTH_DECIMALS = 6

#: The width assignment a rewritten card drops: the wrapper states it itself.
_WIDTH_ASSIGNMENT_RE = re.compile(r"\s+w\s*=\s*\S+", re.IGNORECASE)

#: ``(lowercased generic model, width in um) -> (generic model, wrapper)``.
_Selections = dict[tuple[str, float], tuple[str, str]]


def _fixed_width_wrappers(deck: str) -> dict[str, list[tuple[float, str]]]:
    """``<generic parent subckt> -> [(fixed width in um, wrapper subckt), ...]``
    from the bindings ``klt lvs`` ingests wrappers with (issue #2459); empty for
    a deck that curates none."""
    try:
        bindings = build_device_binding_map(deck)
    except ModelBindingError:
        return {}
    resistors = {n: b for n, b in bindings.items() if b.kind == "resistor"}
    parents = {
        binding.device_class: name
        for name, binding in resistors.items()
        if binding.fixed_width_um is None
    }
    wrappers: dict[str, list[tuple[float, str]]] = {}
    for name, binding in resistors.items():
        if binding.fixed_width_um is not None and binding.device_class in parents:
            variants = wrappers.setdefault(parents[binding.device_class], [])
            variants.append((binding.fixed_width_um, name))
    return wrappers


def _width_um(assignments: _Assignments) -> tuple[bool, float | None]:
    """``(stated, width)`` for a card's ``w=``; the last assignment wins, and
    the width is ``None`` when it is not a plain number."""
    stated = [value for name, value in assignments if name.lower() == "w"]
    if not stated:
        return False, None
    number = _number(stated[-1])
    return True, None if number is None else round(number, _WIDTH_DECIMALS)


def _requested_wrappers(
    cards: Sequence[tuple[str, _Assignments]],
    wrappers: Mapping[str, Sequence[tuple[float, str]]],
) -> _Selections:
    """The ``(generic, width)`` pairs the reference asks to see as wrappers.

    A pair qualifies when the reference instantiates that width's wrapper and
    does not also call the generic parent at that width -- with both spellings
    an extracted card could stand for either. A generic reference card whose
    ``w`` is not a plain number could be any width, so it rules out its whole
    family. A generic card that states no ``w`` takes the model's default,
    which is not a curated width.
    """
    named = {model.lower() for model, _ in cards}
    selected: _Selections = {}
    for generic, variants in wrappers.items():
        widths = [
            _width_um(assignments)
            for model, assignments in cards
            if model.lower() == generic.lower()
        ]
        if any(stated and width is None for stated, width in widths):
            continue
        taken = {width for _, width in widths}
        for width_um, wrapper in variants:
            if wrapper.lower() in named and width_um not in taken:
                selected[(generic.lower(), width_um)] = (generic, wrapper)
    return selected


def _rewrite_cards(
    text: str, selected: _Selections
) -> tuple[str, dict[tuple[str, float], int]]:
    """``text`` with every selected generic ``X`` card calling its wrapper, and
    the number of cards rewritten per selection. Other lines are kept verbatim."""
    groups: list[list[str]] = []
    for line in text.splitlines(keepends=True):
        if line.startswith("+") and groups:
            groups[-1].append(line)
        else:
            groups.append([line])

    counts: dict[tuple[str, float], int] = {}
    out: list[str] = []
    for group in groups:
        card = " ".join(
            [group[0].strip(), *(line[1:].strip() for line in group[1:])]
        ).strip()
        parsed = _device_card(card)
        if parsed is not None and parsed[0] == "X":
            _, model, assignments = parsed
            _, width = _width_um(assignments)
            key = (model.lower(), width)
            if width is not None and key in selected:
                card = re.sub(
                    rf"(?<!\S){re.escape(model)}(?!\S)", selected[key][1], card
                )
                ending = group[-1][len(group[-1].rstrip("\r\n")) :]
                out.append(_WIDTH_ASSIGNMENT_RE.sub("", card) + ending)
                counts[key] = counts.get(key, 0) + 1
                continue
        out.extend(group)
    return "".join(out), counts


def _rewrite_file(path: str, selected: _Selections) -> dict[tuple[str, float], int]:
    """Apply ``selected`` to the netlist at ``path`` in place."""
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            text, counts = _rewrite_cards(handle.read(), selected)
        if counts:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
    except OSError as exc:
        raise PexError(
            f"cannot select fixed-width resistor models in {path}: {exc}"
        ) from exc
    return counts


def select_reference_models(
    reference_netlist: str,
    extract_report: dict[str, Any],
    per_top_reports: Sequence[dict[str, Any]],
    device_only_netlist: str | None,
    *,
    deck: str | None,
) -> dict[str, Any]:
    """Rewrite this run's extracted netlists to the fixed-width wrappers
    ``reference_netlist`` instantiates, and return the report fields that
    disclose it: ``{"model_selections": [...]}``, or ``{}`` when no card of the
    simulated netlist changed (every other run's report is left as it was).

    Every netlist the run wrote is rewritten alike -- the simulated one, a
    multi-top run's published ``-o`` and per-top files, and the device-only
    leg's -- and each report's ``netlist_sha256`` is refreshed to match.
    """
    wrappers = _fixed_width_wrappers(deck) if deck else {}
    if not reference_netlist or not wrappers:
        return {}
    reports = [extract_report, *per_top_reports]
    *_, cards = _reference_devices(
        _read_text(reference_netlist) or "",
        reference_netlist,
        _device_subckts(deck) | {generic.lower() for generic in wrappers},
        {str(report["top"]).lower() for report in per_top_reports},
    )
    selected = _requested_wrappers(cards, wrappers)
    if not selected:
        return {}

    simulated = os.path.abspath(extract_report["netlist_path"])
    others = [
        *(report["netlist_path"] for report in per_top_reports),
        extract_report.get("published_netlist_path"),
        device_only_netlist,
    ]
    counts = _rewrite_file(simulated, selected)
    if not counts:
        return {}
    for path in {os.path.abspath(path) for path in others if path} - {simulated}:
        _rewrite_file(path, selected)
    for report in reports:
        report["netlist_sha256"] = sha256_file(report["netlist_path"])

    return {
        "model_selections": [
            {
                "extracted_model": selected[key][0],
                "selected_model": selected[key][1],
                "width_um": key[1],
                "cards": count,
            }
            for key, count in sorted(counts.items())
        ]
    }

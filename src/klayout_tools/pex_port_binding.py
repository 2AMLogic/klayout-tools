"""``klt pex --bind-pins-by-name`` (issue #11157): bind the DUT's ports by name.

``klt pex`` reuses one testbench ``X...`` line on both legs, and SPICE binds
it by position. Under this opt-in each extracted leg simulates a copy of its
netlist whose top ``.SUBCKT`` header lists the schematic's ports, in the
schematic's order, so that line connects the same nets on both legs. Only the
header changes: every card, node name and hierarchy path stays as extracted.

The one port allowed on the extracted side alone is a parasitic substrate
reference (``vsubs`` and its ``_iso<n>`` variants). It leaves the header and
is tied to node ``0`` inside the subcircuit, through the same 1 mohm card
``--substrate-tie-ohms 0`` writes. A resistor rather than a 0 V source, so a
testbench that already ties the same global net cannot make a singular loop.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Sequence
from typing import Any, NamedTuple

from ._spice_text import strip_spice_inline_comment
from ._spice_tokens import spice_nodes, split_spice_tokens
from ._text import read_text
from .decks import get_extraction_deck
from .extract_base import substrate_tie_written_ohms
from .pex_errors import PexError
from .pex_netlist_text import _ENDS_RE, _SUBCKT_RE

#: ``error.code`` for a port set that cannot be bound by name.
PIN_NAME_MISMATCH_CODE = "pin_name_mismatch"

_FLAG = "--bind-pins-by-name"


def _refuse(message: str) -> PexError:
    return PexError(f"{_FLAG}: {message}", code=PIN_NAME_MISMATCH_CODE)


def _refuse_repeated(pins: Sequence[str], where: str) -> None:
    folded = [pin.lower() for pin in pins]
    repeated = sorted({pin for pin in folded if folded.count(pin) > 1})
    if repeated:
        raise _refuse(
            f"{where} names these ports more than once (names compare "
            f"case-insensitively): {', '.join(repeated)}"
        )


def schematic_ports(reference_netlist: str, top: str) -> list[str]:
    """The ports the schematic DUT's own ``.subckt <top>`` declares."""
    header = _top_header((read_text(reference_netlist) or "").splitlines(), top)
    if header is None:
        raise _refuse(
            f"the schematic DUT {reference_netlist} declares no `.subckt "
            f"{top}`, so it has no port names to bind by"
        )
    _refuse_repeated(header.pins, f"the schematic `.subckt {top}`")
    return header.pins


def _substrate_ports(deck_name: str | None, extract_report: dict) -> set[str]:
    """Lower-cased names of the parasitic substrate reference nets: the deck's
    own substrate net plus every net this extraction tied to ground."""
    tie = (extract_report.get("parasitics") or {}).get("substrate_dc_tie") or {}
    names = {entry["net"].lower() for entry in tie.get("nets", [])}
    if deck_name is not None:
        names.add(get_extraction_deck(deck_name).substrate_net.lower())
    return names


class _Header(NamedTuple):
    """One ``.subckt`` header: its ``[start, end)`` line indexes (``+``
    continuations and the comments between them included) and its parts."""

    start: int
    end: int
    name: str
    pins: list[str]
    params: list[str]


def _top_header(lines: Sequence[str], top: str) -> _Header | None:
    """The file-scope ``.subckt <top>`` header of ``lines``. Unlike
    ``_subckt_interfaces`` this skips a comment line inside the header, so
    both netlists' ports and the rewritten block come from one reading."""
    depth = 0
    for start, line in enumerate(lines):
        code = strip_spice_inline_comment(line)
        if _ENDS_RE.match(code):
            depth = max(0, depth - 1)
            continue
        match = _SUBCKT_RE.match(code)
        if match is None:
            continue
        depth += 1
        if depth > 1 or split_spice_tokens(match["body"])[0].lower() != top.lower():
            continue
        parts, end = [match["body"]], start + 1
        for index in range(start + 1, len(lines)):
            text = strip_spice_inline_comment(lines[index]).strip()
            if text.startswith("+"):
                parts.append(text[1:])
                end = index + 1
            elif text and not text.startswith("*"):
                break
        name, *rest = split_spice_tokens(" ".join(parts))
        tail = next(
            (
                index
                for index, token in enumerate(rest)
                if "=" in token or token.lower() in ("params:", "param:")
            ),
            len(rest),
        )
        return _Header(start, end, name, spice_nodes(rest[:tail]), rest[tail:])
    return None


def bound_netlist_text(
    text: str,
    *,
    top: str,
    schematic_pins: Sequence[str],
    substrate: Collection[str],
) -> tuple[str, list[str], list[str]]:
    """``(bound text, extracted ports as written, grounded ports)`` for one
    extracted-leg netlist. Raises when a port is on one side only, other than
    a substrate reference absent from the schematic."""
    lines = text.splitlines(keepends=True)
    header = _top_header(lines, top)
    if header is None:
        raise _refuse(f"the extracted netlist declares no `.subckt {top}`")
    name, pins = header.name, header.pins
    _refuse_repeated(pins, f"the extracted `.SUBCKT {name}`")
    by_name = {pin.lower(): pin for pin in pins}
    wanted = [pin.lower() for pin in schematic_pins]
    schematic_only = [p for p in schematic_pins if p.lower() not in by_name]
    extracted_only = [
        p for p in pins if p.lower() not in wanted and p.lower() not in substrate
    ]
    if schematic_only or extracted_only:
        raise _refuse(
            f"the port names of `{name}` differ. Only in the schematic: "
            f"{', '.join(schematic_only) or '(none)'}. Only in the extracted "
            f"netlist: {', '.join(extracted_only) or '(none)'}. A substrate "
            "reference absent from the schematic is the only port allowed on "
            "one side"
        )
    grounded = [pin for pin in pins if pin.lower() not in wanted]
    ohms = substrate_tie_written_ohms(0)
    lines[header.start : header.end] = [
        " ".join([".SUBCKT", name, *(by_name[p] for p in wanted), *header.params])
        + "\n",
        *(f"R{net}_portbind {net} 0 {ohms:g}\n" for net in grounded),
    ]
    return "".join(lines), pins, grounded


def bind_leg_ports(
    enabled: bool,
    *,
    reference_netlist: str,
    top: str,
    schematic_top: str | None,
    deck_name: str | None,
    extract_report: dict[str, Any],
    extracted: str,
    device_only: str | None,
    work_dir: str,
) -> tuple[str, str | None, dict[str, Any]]:
    """``(extracted leg netlist, device-only leg netlist, report fields)``.

    Without the opt-in the inputs come back untouched with no report field.
    With it, each leg netlist is a bound copy under ``work_dir``; the report's
    ``port_binding`` block describes the extracted (parasitic) leg's."""
    if not enabled:
        return extracted, device_only, {}
    pins = schematic_ports(reference_netlist, schematic_top or top)
    substrate = _substrate_ports(deck_name, extract_report)

    def bind(path: str, side: str) -> tuple[str, list[str], list[str]]:
        text, extracted_pins, grounded = bound_netlist_text(
            read_text(path) or "",
            top=top,
            schematic_pins=pins,
            substrate=substrate,
        )
        bound_path = os.path.join(work_dir, f"dut.{side}-dut.by-name.spice")
        with open(bound_path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return bound_path, extracted_pins, grounded

    bound, extracted_pins, grounded = bind(extracted, "extracted")
    return (
        bound,
        device_only and bind(device_only, "device-only")[0],
        {
            "port_binding": {
                "mode": "name",
                "subcircuit": top,
                "schematic_pins": list(pins),
                "extracted_pins": list(extracted_pins),
                "grounded_ports": grounded,
            }
        },
    )

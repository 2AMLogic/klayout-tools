"""Which cell stands in which pad slot, for one chip request (issue #11568).

:func:`assign` applies the checks among the **selected** block slots (design
note section 3.4: overlap under the gap rule, a pad slot claimed twice, so EH
alone or CH alone passes and both fail), then gives every pad slot of the die
one library cell: a signal cell chosen from ``io_type`` and ``cell``, a supply
cell from ``power_domains[].pads``, or the library's ``unused_cell``. Each
slot the request names also gets the power domain it belongs to, which is what
decides where the ring breaks.

Only what the pad ring needs is checked here; the request-driven ``check``
stage (section 6.1: block pins, directions, ``fed_by`` ties) ships later.

A leaf of the ``klt chip`` verb group: pure data in, findings out.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .chip_die import BlockSlot, Die
from .chip_model import to_nm, um_box, um_text
from .io_library_description import SIGNAL_ROLES, SUPPLY_ROLES, finding


@dataclass
class Pad:
    """One pad slot's cell. ``net`` is the chip port of a signal pad;
    ``io_type`` is ``None`` for a supply pad and an unassigned slot."""

    slot: str
    cell: str
    net: str
    io_type: str | None = None
    rail: str | None = None
    domain: str | None = None
    assigned: bool = False


@dataclass
class Assignment:
    pads: dict[str, Pad]
    findings: list[dict[str, Any]] = field(default_factory=list)


def _separation(a: tuple, b: tuple) -> tuple[float, bool]:
    """``(distance between two boxes, whether they overlap or touch)``."""
    dx = max(a[0] - b[2], b[0] - a[2])
    dy = max(a[1] - b[3], b[1] - a[3])
    return math.hypot(max(dx, 0), max(dy, 0)), dx <= 0 and dy <= 0


def _between(a: tuple, b: tuple) -> tuple[int, int, int, int]:
    """The intersection of two boxes, or the space between them."""
    xs = sorted((max(a[0], b[0]), min(a[2], b[2])))
    ys = sorted((max(a[1], b[1]), min(a[3], b[3])))
    return xs[0], ys[0], xs[1], ys[1]


def _check_block_pair(
    findings: list, gap: int, one: tuple[str, BlockSlot], two: tuple[str, BlockSlot]
) -> None:
    subjects = (("block", one[0]), ("block", two[0]))
    for pad in sorted(set(one[1].pad_slots) & set(two[1].pad_slots)):
        findings.append(
            finding(
                "chip.pad_double_assigned",
                f"pad slot '{pad}' is owned by both block '{one[0]}' (slot "
                f"{one[1].name}) and block '{two[0]}' (slot {two[1].name})",
                ("pad", pad),
                *subjects,
            )
        )
    distance, touching = _separation(one[1].outline, two[1].outline)
    if touching or distance < gap:
        how = (
            "overlaps or touches"
            if touching
            else f"is {um_text(round(distance))} um from"
        )
        findings.append(
            finding(
                "chip.block_overlap",
                f"block '{one[0]}' (slot {one[1].name}) {how} block '{two[0]}' "
                f"(slot {two[1].name}); the minimum block gap is {um_text(gap)} um",
                *subjects,
                location_um=um_box(_between(one[1].outline, two[1].outline)),
            )
        )


def _selected_blocks(
    die: Die, request: dict, findings: list
) -> list[tuple[str, BlockSlot, str]]:
    domains = {d["name"] for d in request["power_domains"]}
    selected = []
    for block in request["blocks"]:
        if block["domain"] not in domains:
            findings.append(
                finding(
                    "chip.domain_unknown",
                    f"block '{block['id']}' names power domain "
                    f"'{block['domain']}', which the request does not declare",
                    ("block", block["id"]),
                    ("domain", block["domain"]),
                )
            )
        slot = die.block_slots.get(block["slot"])
        if slot is None:
            findings.append(
                finding(
                    "chip.slot_unknown",
                    f"block '{block['id']}' selects slot '{block['slot']}', which "
                    f"die '{die.name}' does not offer",
                    ("block", block["id"]),
                    ("slot", block["slot"]),
                )
            )
            continue
        selected.append((block["id"], slot, block["domain"]))
    gap = to_nm(request.get("minimum_block_gap_um", 10), "minimum_block_gap_um")
    for index, (name, slot, _) in enumerate(selected):
        for other, other_slot, _ in selected[index + 1 :]:
            _check_block_pair(findings, gap, (name, slot), (other, other_slot))
    return selected


def _connected_blocks(entry: dict, blocks: dict[str, str]) -> list[str]:
    """The blocks a pad is wired to: ``connects`` first, then every
    ``<block>.<pin>`` cell override."""
    named = [entry["connects"]["block"]] if "connects" in entry else []
    for value in entry.get("cell_overrides", {}).values():
        block, dot, _ = value.partition(".")
        if dot and block in blocks:
            named.append(block)
    return named


class _Assigner:
    def __init__(self, die: Die, request: dict, library: dict):
        self.die = die
        self.request = request
        self.library = library
        self.cells = {cell["name"]: cell for cell in library["cells"]}
        self.findings: list[dict[str, Any]] = []
        self.pads: dict[str, Pad] = {}

    def add(self, code: str, message: str, *subjects: tuple[str, str]) -> None:
        self.findings.append(finding(code, message, *subjects))

    def claim(self, slot: str) -> bool:
        """Whether ``slot`` exists and no earlier request entry took it."""
        if slot not in self.die.pad_slots:
            self.add(
                "chip.slot_unknown",
                f"pad slot '{slot}' is not a slot of die '{self.die.name}'",
                ("slot", slot),
            )
            return False
        if slot in self.pads:
            self.add(
                "chip.pad_double_assigned",
                f"pad slot '{slot}' is assigned twice by the request",
                ("pad", slot),
            )
            return False
        return True

    def supply_pad(self, domain: str, entry: dict) -> None:
        slot, name, rail = entry["slot"], entry["cell"], entry["rail"]
        cell = self.cells.get(name)
        if cell is None or cell["role"] not in SUPPLY_ROLES:
            self.add(
                "chip.cell_unknown",
                f"pad slot '{slot}': '{name}' is not a power or ground cell of "
                f"library '{self.library['name']}'",
                ("slot", slot),
                ("cell", name),
            )
            return
        role = self.library["rail_roles"].get(rail)
        if cell.get("feeds") != rail or role != cell["role"]:
            self.add(
                "chip.feed_role_mismatch",
                f"pad slot '{slot}': cell '{name}' is a {cell['role']} pad "
                f"feeding {cell.get('feeds')}, not rail '{rail}'"
                + (f" ({role})" if role else ""),
                ("slot", slot),
                ("cell", name),
            )
            return
        if self.claim(slot):
            self.pads[slot] = Pad(
                slot, name, slot, rail=rail, domain=domain, assigned=True
            )

    def signal_cell(self, entry: dict) -> str | None:
        """The cell ``io_type`` and ``cell`` select (section 6.1)."""
        slot, io_type, named = entry["slot"], entry["io_type"], entry.get("cell")
        if named is not None and named not in self.cells:
            self.add(
                "chip.cell_unknown",
                f"pad slot '{slot}': '{named}' is not a cell of library "
                f"'{self.library['name']}'",
                ("slot", slot),
                ("cell", named),
            )
            return None
        if io_type == "unused":
            name = named or self.library.get("unused_cell")
            if name is None or self.cells[name]["role"] not in SIGNAL_ROLES:
                self.add(
                    "chip.unused_cell_invalid",
                    f"pad slot '{slot}' is unused and the library names no "
                    "signal or analog cell for it",
                    ("slot", slot),
                )
                return None
            return name
        candidates = sorted(
            name
            for name, cell in self.cells.items()
            if io_type in cell.get("modes", {})
        )
        if named is None and len(candidates) > 1:
            self.add(
                "chip.io_type_ambiguous",
                f"pad slot '{slot}': several cells serve io_type '{io_type}', set "
                f"cell to one of {', '.join(candidates)}",
                ("slot", slot),
                *(("cell", c) for c in candidates),
            )
            return None
        name = named or (candidates[0] if candidates else None)
        if name not in candidates:
            self.add(
                "chip.io_type_unknown",
                f"pad slot '{slot}': "
                + (f"cell '{name}' does not serve" if name else "no cell serves")
                + f" io_type '{io_type}'",
                ("slot", slot),
            )
            return None
        return name

    def signal_pad(self, entry: dict, blocks: dict[str, str]) -> None:
        slot = entry["slot"]
        connected = _connected_blocks(entry, blocks)
        for block in connected:
            if block not in blocks:
                self.add(
                    "chip.block_unknown",
                    f"pad slot '{slot}' connects to block '{block}', which the "
                    "request does not declare",
                    ("pad", slot),
                    ("block", block),
                )
                return
        name = self.signal_cell(entry)
        if name is None or not self.claim(slot):
            return
        io_type = entry["io_type"]
        self.pads[slot] = Pad(
            slot,
            name,
            entry.get("net", slot),
            io_type=None if io_type == "unused" else io_type,
            domain=blocks[connected[0]] if connected else None,
            assigned=io_type != "unused",
        )

    def check_owners(self, selected: list) -> None:
        """A pad wired to a block, or supplying a domain, does not stand in a
        slot another selected block owns."""
        owners: dict[str, tuple[str, str]] = {}
        for block, slot, domain in selected:
            for pad in slot.pad_slots:
                owners.setdefault(pad, (block, domain))
        uses = []
        for entry in self.request["pads"]:
            if "connects" in entry and entry["slot"] in owners:
                block = entry["connects"]["block"]
                if owners[entry["slot"]][0] != block:
                    uses.append((entry["slot"], f"connects to block '{block}'"))
        for domain in self.request["power_domains"]:
            for entry in domain.get("pads", []):
                owner = owners.get(entry["slot"])
                if owner and owner[1] != domain["name"]:
                    uses.append((entry["slot"], f"supplies domain '{domain['name']}'"))
        for slot, use in uses:
            self.add(
                "chip.pad_double_assigned",
                f"pad slot '{slot}' is owned by block '{owners[slot][0]}' but {use}",
                ("pad", slot),
                ("block", owners[slot][0]),
            )

    def unassigned(self) -> None:
        name = self.library.get("unused_cell") or ""
        missing = [s for s in self.die.pad_slots if s not in self.pads]
        if missing and name not in self.cells:
            self.add(
                "chip.unused_cell_invalid",
                f"{len(missing)} pad slot(s) are unassigned and the library names "
                "no unused_cell",
                *(("slot", s) for s in missing),
            )
            return
        for slot in missing:
            self.pads[slot] = Pad(slot, name, slot)


def assign(die: Die, request: dict, library: dict) -> Assignment:
    """The cell of every pad slot of ``die`` for a validated ``request`` on
    the loaded ``library`` report (``load_io_library``'s ``io_library``)."""
    work = _Assigner(die, request, library)
    selected = _selected_blocks(die, request, work.findings)
    if work.findings:
        return Assignment({}, work.findings)
    for domain in request["power_domains"]:
        for entry in domain.get("pads", []):
            work.supply_pad(domain["name"], entry)
    blocks = {block["id"]: block["domain"] for block in request["blocks"]}
    for entry in request["pads"]:
        work.signal_pad(entry, blocks)
    work.check_owners(selected)
    if not work.findings:
        work.unassigned()
    return Assignment(work.pads, work.findings)


__all__ = ["Assignment", "Pad", "assign"]

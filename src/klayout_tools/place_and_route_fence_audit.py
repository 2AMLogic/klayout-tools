"""Inserted repeaters next to a hard placement fence (issue #11303).

``repair_design``, ``repair_timing`` and ``clock_tree_synthesis`` insert
buffers after the fences are installed, and on OpenROAD
``26Q3-1510-g6cb3f2b704`` none of them joins the ``dbGroup`` of a fence the
new buffer's own net runs into (measured: the ``place`` and ``cts`` DEF
``GROUPS`` sections held only the linked cells). The legalizer therefore
puts such a buffer wherever it finds a site, typically in the space beside a
full fence. For a request with a hard fence, every stage from ``place`` on
gets :func:`fence_audit_lines`, and nothing else changes:

* ``klt_fence_record`` runs at ``floorplan``, right after the fences are
  installed, and writes every instance then in the block, with the group it
  joined, to ``<top>_fence_members.txt``. That record, not a cell's
  ``+ SOURCE`` (which a DEF floorplan's linked cells keep), says which cells
  are linked and which are fence members, here and in the hard fence check.
* ``klt_fence_bind`` runs before ``detailed_placement`` and adds every
  inserted repeater a fence qualifies for to the fence's group, so the
  legalizer keeps it inside the region (measured on the same build: bound
  repeaters that sat outside the fence move in).
* ``klt_fence_dump`` writes the stage's connectivity model to
  ``<top>_<stage>_fence_audit.txt``, which :func:`response_fields` reads into
  the response's ``fence_audit``: per fence and per completed stage, the
  qualifying inserted repeaters whose placed origin ended up outside
  ``region_um``. A repeater qualifies for a fence when its upstream driver,
  traced through inserted repeaters, is a member resolved when the fence was
  installed, or when its downstream loads, traced the same way, are nonempty
  and all such members. A top-level port is an external endpoint. A cell
  inserted later whose name happens to match a fence glob is not a member.
  Should the legalizer be unable to fit a fence's repeaters, the stage runs
  again without the binder (:mod:`klayout_tools.place_and_route_fence_release`)
  and the repeaters are reported instead.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from ._tcl import tcl_literal
from .place_and_route_base import STAGE_ORDER
from .place_and_route_fence_audit_tcl import AUDIT_TCL, RECORD_TCL
from .place_and_route_fence_release import BIND_LINE
from .place_and_route_groups import FENCE, region_kind
from .place_and_route_pins import _inside_region, match_pins

#: The stages that write a connectivity model; ``floorplan`` inserts nothing.
AUDIT_STAGES = ("place", "cts", "route")


def hard_fences(groups: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """The validated groups that are enforced ``fence`` regions."""
    return [group for group in groups or [] if region_kind(group) == FENCE]


_MODEL_SUFFIX = "_fence_audit.txt"
#: The load a top-level port puts on a net; no instance has this name.
_PORT = ""


def members_file_name(hdl_toplevel: str) -> str:
    """The installation record ``floorplan`` writes."""
    return f"{hdl_toplevel}_fence_members.txt"


def audit_file_name(hdl_toplevel: str, stage: str) -> str:
    """The connectivity model a stage's Tcl writes for :func:`response_fields`."""
    return f"{hdl_toplevel}_{stage}{_MODEL_SUFFIX}"


@dataclass(frozen=True)
class FenceAuditTcl:
    """Where a stage's script splices the audit: the proc declarations, the
    bind call before ``detailed_placement`` and the dump before ``write_def``
    (at ``floorplan``, the installation record after the fences). All three
    empty is "emit nothing"."""

    declarations: list[str] = field(default_factory=list)
    before_legalization: list[str] = field(default_factory=list)
    before_def: list[str] = field(default_factory=list)


_NOTHING = FenceAuditTcl()


def fence_audit_lines(
    stage: str,
    groups: list[dict[str, Any]] | None,
    output_dir: str,
    hdl_toplevel: str,
) -> FenceAuditTcl:
    """The audit Tcl for ``stage``: empty without a hard fence (so a request
    with none, guides included, emits the script it did before).
    ``floorplan`` only records; ``route`` only dumps: nothing legalizes
    there."""
    if not hard_fences(groups):
        return _NOTHING
    record = tcl_literal(os.path.join(output_dir, members_file_name(hdl_toplevel)))
    if stage not in AUDIT_STAGES:
        call = f"klt_fence_record {record}"
        return FenceAuditTcl(before_def=[*RECORD_TCL.splitlines(), call])
    dump = os.path.join(output_dir, audit_file_name(hdl_toplevel, stage))
    return FenceAuditTcl(
        [*AUDIT_TCL.splitlines(), f"set klt_fence_record {record}"],
        [BIND_LINE] if stage != "route" else [],
        [f"klt_fence_dump {tcl_literal(dump)}"],
    )


def retained_artifacts(
    groups: list[dict[str, Any]] | None, hdl_toplevel: str, stage: str
) -> list[str]:
    """The record or model ``stage`` must keep on disk for a resumed run."""
    if not hard_fences(groups):
        return []
    if stage not in AUDIT_STAGES:
        return [members_file_name(hdl_toplevel)]
    return [audit_file_name(hdl_toplevel, stage)]


def evidence_complete(output_dir: str, artifacts: list[str]) -> bool:
    """Whether the record and models among a stage's ``artifacts`` read back
    whole, so a resumed run may go by them."""
    readers = ((_MODEL_SUFFIX, read_fence_audit), ("_members.txt", read_fence_members))
    return all(
        read(os.path.join(output_dir, name)) is not None
        for name in artifacts
        for suffix, read in readers
        if name.endswith(suffix)
    )


@dataclass
class _Instance:
    master: str
    x: int
    y: int
    linked: bool  # existed when the fences were installed
    group: str | None
    placed: bool
    pins: list[tuple[str, str]] = field(default_factory=list)  # (io type, net)

    def net(self, io_type: str) -> str | None:
        return next((net for io, net in self.pins if io == io_type), None)


@dataclass
class FenceModel:
    """One stage's ``klt_fence_dump``: database units per micron, cells and
    the nets that load a top-level port."""

    scale: int
    instances: dict[str, _Instance]
    port_loads: set[str]


def _tcl_words(line: str) -> list[str]:
    """The elements of one Tcl list ``line`` as ``[list ...]`` wrote it."""
    words: list[str] = []
    index, end = 0, len(line)
    while index < end:
        while index < end and line[index] == " ":
            index += 1
        if index == end:
            break
        if line[index] == "{":
            depth, close = 0, index
            while close < end:
                char = line[close]
                if char == "\\":
                    close += 2
                    continue
                depth += (char == "{") - (char == "}")
                if depth == 0:
                    break
                close += 1
            words.append(line[index + 1 : close])
            index = close + 1
            continue
        plain: list[str] = []
        while index < end and line[index] != " ":
            if line[index] == "\\":
                index += 1
            plain.append(line[index])
            index += 1
        words.append("".join(plain))
    return words


def _read_records(path: str) -> list[list[str]] | None:
    """The words of each line of a whole file: one that reads and ends with
    the count of the lines before it (else truncated)."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, ValueError):
        return None
    if not lines or _tcl_words(lines[-1]) != ["end", str(len(lines) - 1)]:
        return None
    return [_tcl_words(line) for line in lines]


def read_fence_members(path: str) -> set[str] | None:
    """The fence members ``klt_fence_record`` wrote to ``path``, spelled as a
    DEF reader spells them (no escaping backslashes), or ``None`` when the
    record is unreadable, malformed or truncated."""
    records = _read_records(path)
    if records is None:
        return None
    try:
        return {w[1].replace("\\", "") for w in records if w[:1] == ["inst"] and w[2]}
    except IndexError:
        return None


def read_fence_audit(path: str) -> FenceModel | None:
    """The model ``klt_fence_dump`` wrote to ``path``, or ``None`` when the
    file is unreadable, malformed, truncated or lacks its ``units`` header."""
    records = _read_records(path)
    if records is None:
        return None
    try:
        scale: int | None = None
        instances: dict[str, _Instance] = {}
        port_loads: set[str] = set()
        for words in records:
            if not words:
                continue
            if words[0] == "units":
                scale = int(words[1])
            elif words[0] == "inst":
                name, master, x, y, linked, group, placed = words[1:8]
                instances[name] = _Instance(
                    master, int(x), int(y), linked == "1", group or None, placed == "1"
                )
            elif words[0] == "pin":
                instances[words[1]].pins.append((words[3], words[5]))
            elif words[0] == "port" and words[2] != "INPUT":
                port_loads.add(words[3])
    except (ValueError, IndexError, KeyError):
        return None
    return None if scale is None else FenceModel(scale, instances, port_loads)


def _repeaters(model: FenceModel) -> dict[str, _Instance]:
    """The inserted cells with one signal input and one signal output."""
    return {
        name: cell
        for name, cell in model.instances.items()
        if not cell.linked
        and len(cell.pins) == 2
        and {io for io, _ in cell.pins} == {"INPUT", "OUTPUT"}
    }


def _members(model: FenceModel, group: dict[str, Any]) -> set[str]:
    """The linked cells OpenDB holds in the fence's group: the identities the
    installer resolved, and the set the binder reads. The request patterns only
    identify that group, matched as the installer matches them, without the
    database's escaping backslashes."""
    linked = {n: cell for n, cell in model.instances.items() if cell.linked}
    plain = {name.replace("\\", ""): name for name in linked}
    owners = {
        linked[plain[hit]].group
        for pattern in group["instances"]
        for hit in match_pins(pattern, list(plain))
    }
    return {name for name, cell in linked.items() if cell.group in owners - {None}}


def _connectivity(
    model: FenceModel,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Each net's driving instance and its loads, over every connected
    terminal, with :data:`_PORT` among the loads of a top-level port's net."""
    drivers: dict[str, str] = {}
    loads = {net: [_PORT] for net in model.port_loads}
    for name, cell in model.instances.items():
        for io, net in cell.pins:
            if io == "OUTPUT":
                drivers[net] = name
            elif io in ("INPUT", "INOUT"):  # a bidirectional pin is a load
                loads.setdefault(net, []).append(name)
    return drivers, loads


def _endpoint_driver(
    name: str, repeaters: dict[str, _Instance], drivers: dict[str, str]
) -> str | None:
    """The non-repeater instance driving ``name`` (``None`` for a port)."""
    seen = {name}
    driver = None
    while True:
        driver = drivers.get(repeaters[name].net("INPUT") or "")
        if driver not in repeaters or driver in seen:
            return driver
        seen.add(driver)
        name = driver


def _endpoint_loads(
    name: str, repeaters: dict[str, _Instance], loads: dict[str, list[str]]
) -> set[str]:
    """The non-repeater instances ``name`` drives, with :data:`_PORT` for a
    top-level port."""
    found: set[str] = set()
    seen = {name}
    stack = [name]
    while stack:
        for load in loads.get(repeaters[stack.pop()].net("OUTPUT") or "", ()):
            if load in repeaters:
                if load not in seen:
                    seen.add(load)
                    stack.append(load)
            else:
                found.add(load)
    return found


def escaped_repeaters(model: FenceModel, group: dict[str, Any]) -> list[dict[str, Any]]:
    """The fence's qualifying inserted repeaters whose placed origin lies
    outside the closed ``region_um``, by name. ``qualified_by`` says whether
    the member driver, the member loads or both qualified; ``driver`` is the
    traced driver (``None`` for a top-level port) and ``loads`` the traced
    instance loads (a port among them fails the loads rule but is not listed)."""
    repeaters = _repeaters(model)
    drivers, loads = _connectivity(model)
    members = _members(model, group)
    region = group["region_um"]
    escaped: list[dict[str, Any]] = []
    for name in sorted(repeaters):
        cell = repeaters[name]
        by = []
        driver = _endpoint_driver(name, repeaters, drivers)
        if driver in members:
            by.append("driver")
        fanout = _endpoint_loads(name, repeaters, loads)
        if fanout and fanout <= members:
            by.append("loads")
        in_region = _inside_region(cell.x, cell.y, region, model.scale)
        if not by or not cell.placed or in_region:
            continue
        escaped.append(
            {
                "name": name,
                "master": cell.master,
                "x_um": round(cell.x / model.scale, 4),
                "y_um": round(cell.y / model.scale, 4),
                "group": cell.group,
                "qualified_by": by,
                "driver": driver,
                "loads": sorted(fanout - {_PORT}),
            }
        )
    return escaped


def response_fields(
    groups: list[dict[str, Any]] | None,
    output_dir: str,
    hdl_toplevel: str,
    target_stage: str,
    error: type[Exception],
) -> dict[str, Any]:
    """The response's ``fence_audit``: per hard fence, one entry per
    completed audited stage with its escapes (``[]`` once checked and found
    clean). ``{}`` without a hard fence. A stage that ran always wrote its
    model before its checkpoint, so a missing or truncated one is refused
    rather than reported as clean."""
    fences = hard_fences(groups)
    if not fences:
        return {}
    reached = STAGE_ORDER.index(target_stage)
    audit: list[dict[str, Any]] = []
    for group in fences:
        stages: list[dict[str, Any]] = []
        for stage in AUDIT_STAGES:
            if STAGE_ORDER.index(stage) > reached:
                break
            model = read_fence_audit(
                os.path.join(output_dir, audit_file_name(hdl_toplevel, stage))
            )
            if model is None:
                raise error(
                    f"no complete inserted-repeater evidence for placement fence "
                    f"{group['name']!r} after the '{stage}' stage"
                )
            stages.append({"stage": stage, "escaped": escaped_repeaters(model, group)})
        audit.append({"name": group["name"], "stages": stages})
    return {"fence_audit": audit}

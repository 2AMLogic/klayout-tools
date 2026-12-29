"""Derived power-connectivity verdict for the FinFET gate-level route
(issue #5757).

On ``reference.form: "gate-level-verilog"`` with a FinFET ``layout.deck``
(issue #4462/#4463), every instantiated library cell is expanded to its
transistor-level CDL body with its own power/ground pins, so supply
connectivity takes part in the ordinary compare. The route has always said
so in ``power_connectivity.reason`` -- and then reported ``"unchecked"``
anyway, leaving the evidence the compare itself produced unreported. That
collided with ``docs/design-evidence-tiers.md``: item 11's digital
power-delivery branch requires ``power_connectivity.status == "match"``
(``signoff_power_delivery._pdn_branch_reason``), which was unreachable by
construction on the one route the same document steers routed digital
blocks through.

:func:`derive_finfet_gate_level_power` turns that evidence into the
verdict, **after** the compare -- called from
:func:`klayout_tools.lvs_report.assemble_lvs_report`, the one place the
final compare ``status`` and the ``net_correspondence`` are both in scope.
A ``match`` is derived only when every input that could refute it holds:

* the compare itself matched (never a clean verdict on a failed compare),
* the run did not opt out via ``options.power_connectivity: false`` (the
  caller asked for no power-connectivity evidence at all),
* and at least one requested supply net -- an entry of ``options.supply_nets``,
  the resolved allowlist the report already echoes -- is proven on a matched
  ``net_correspondence`` row: the same alias-membership rule
  ``signoff_power_delivery._lvs_reference_carries_supplies`` applies on the
  grading side, so the producer and the grader agree on what "the supplies
  took part in the compare" means. ``options.supply_nets`` is a candidate
  allowlist (it scopes the additive ``net.supply_fragmented`` finding), not a
  declaration that this block has all of those rails, so the guard grades the
  intersection -- the allowlist entries the matched compare actually proved --
  and requires it non-empty. An empty allowlist
  (``options.supply_nets: []``, the documented way to disable the
  fragmentation finding) proves nothing and never derives a verdict, and
  rails floating under names the allowlist does not cover are never counted.
* and the compare accounts for the device-less reference cells. With explicit
  abstraction, every such cell must survive on both sides with the same named
  interface. Otherwise :func:`ungraded_device_less_cells` lists the cells
  with no device and at least one pin filed as neither a rail
  (:data:`klayout_tools.verilog_netlist.RAIL_PIN_NAMES`) nor an entry of
  ``options.supply_nets`` (issue #11263). An ungraded cell keeps the verdict
  ``unchecked``, with a ``reason`` naming each cell and its pins.

Any input not holding leaves the ``unchecked`` block exactly as
``lvs_reference_stage`` wrote it, byte-identical -- including its reason --
so every non-deriving report (non-FinFET decks, mismatched compares,
disabled runs, unpaired supplies) is unchanged. The one exception is the
device-less cell guard, which applies only once every other input held: it
is the one refusal a matched compare reads, so it names what was not graded.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .lvs_base import POWER_STATUS_MATCH
from .verilog_netlist import RAIL_PIN_NAMES


def paired_supply_names(
    net_correspondence: Any,
    supply_nets: list[str],
    *,
    tops: tuple[str, str] | None = None,
) -> list[str]:
    """The entries of a resolved ``options.supply_nets`` allowlist that a
    LVS report's ``net_correspondence`` proves, sorted -- the same rule
    :func:`klayout_tools.signoff_power_delivery._lvs_reference_carries_supplies`
    applies to a committed envelope on the grading side (issue #2405), with
    the proof set reported instead of a boolean so the caller can require it
    non-empty and name it.

    A row proves a supply when the row's ``reference`` side is non-empty
    and its ``layout`` alias names the supply: ``klt lvs`` writes a
    label-merged net as ``|``-joined aliases (e.g.
    ``"G_VDDR_M1|MNT_G|VDDR|VDDR1"``), so the requested name qualifies when
    it is *any one* of the row's aliases, not only the full joined string.
    Name comparison is case-insensitive, matching how `klt lvs` itself
    compares power net names.

    ``supply_nets`` is a candidate allowlist -- ``parse_supply_nets``'s
    resolution of ``options.supply_nets``, whose default is the whole
    six-name fragmentation universe -- not a declaration that this block
    has those rails, so nothing here requires every entry to be proven;
    the caller decides what the intersection means. An empty allowlist
    (or no qualifying row) returns ``[]`` -- no supply is proven, and the
    caller must not grade that as evidence.

    ``tops`` names the compared ``(layout, reference)`` top circuits and drops
    every other circuit's rows: a retained macro's own ``VSS ↔ VSS`` pin row
    says nothing about the grid its instances are wired to.
    """
    requested = {name.upper() for name in supply_nets}
    paired: set[str] = set()
    for row in net_correspondence or []:
        if not isinstance(row, dict):
            continue
        circuits = (row.get("layout_circuit"), row.get("reference_circuit"))
        if tops is not None and circuits != tops:
            continue
        layout = row.get("layout")
        reference = row.get("reference")
        if isinstance(layout, str) and isinstance(reference, str) and reference:
            paired.update(alias.upper() for alias in layout.split("|") if alias)
    return sorted(requested & paired)


def ungraded_device_less_cells(
    circuits: Iterable[Any], supply_nets: list[str], *, include_all: bool = False
) -> list[dict[str, Any]]:
    """Issue #11263: the reference cells whose pins no part of the FinFET
    gate-level compare grades, as ``[{"cell": <name>, "pins": [<every declared
    pin>]}]`` sorted by cell name -- ``[]`` when every cell is graded.

    ``circuits`` are the library cells beneath the compared top (the
    reference netlist's reachable circuits without that root, whose own pins
    are the compared top-level ports), read before a flatten can remove them.
    A cell is listed when its **expansion** -- itself and, recursively, every
    circuit it instantiates -- holds no device, and it declares at least one
    pin that is neither a rail name
    (:data:`klayout_tools.verilog_netlist.RAIL_PIN_NAMES`, the pins
    ``convert_gate_level_verilog_expanded`` ties to the module-level net of
    the same name) nor an entry of ``supply_nets`` (the resolved
    ``options.supply_nets`` allowlist, compared case-insensitively like
    :func:`paired_supply_names`). Every pin of a listed cell is reported,
    never a guess at which are supplies: a cell whose only pins are rails
    (the filler shape) declares nothing that needs a device to be verified,
    so it is not listed and does not withhold a verdict from the routed
    blocks that instantiate it. A cell with no pins is not listed either.

    With explicit macro abstraction, include every device-less cell. Only
    after comparing can a surviving pair of named interfaces be credited.
    """
    supplies = {name.upper() for name in supply_nets}
    expanded: dict[str, bool] = {}

    def _holds_devices(circuit: Any) -> bool:
        name = circuit.name
        if name not in expanded:
            # Seeded before the walk so a cyclic definition adds no device.
            expanded[name] = False
            expanded[name] = any(True for _ in circuit.each_device()) or any(
                _holds_devices(sub.circuit_ref()) for sub in circuit.each_subcircuit()
            )
        return expanded[name]

    ungraded: list[dict[str, Any]] = []
    for circuit in circuits:
        if _holds_devices(circuit):
            continue
        pins = [pin.name() for pin in circuit.each_pin()]
        if include_all or any(
            pin.upper() not in RAIL_PIN_NAMES and pin.upper() not in supplies
            for pin in pins
        ):
            ungraded.append({"cell": circuit.name, "pins": pins})
    return sorted(ungraded, key=lambda entry: entry["cell"])


def _withheld_reason(ungraded: list[dict[str, Any]], paired_supplies: list[str]) -> str:
    """The ``unchecked`` reason of a matched compare whose verdict a
    device-less cell withholds (issue #11263): what the compare did prove,
    then every such cell with all of its pins."""
    cells = "; ".join(
        f"{entry['cell']} ({', '.join(entry['pins'])})" for entry in ungraded
    )
    return (
        "reference.form is 'gate-level-verilog' on a FinFET layout.deck: the "
        "compare matched and the requested supply nets that paired in "
        f"net_correspondence ({', '.join(paired_supplies)}) tie the layout "
        "grid to its reference supplies, but the derived 'match' is withheld "
        f"(issue #11263): {len(ungraded)} reference cell(s) beneath the top "
        "hold no devices, directly or through sub-calls, so none of their "
        "pins took part in the expanded-cell compare and supply connectivity "
        "through them is unverified -- klt cannot tell which of their pins "
        f"are supply pins, so every pin is listed: {cells}; the stub-form "
        "pin-to-net check does not apply on this route either"
    )


def _compared_macro_names(
    layout_top: Any, reference_top: Any, selected: list[dict[str, Any]]
) -> set[str]:
    """Credit only instances still present on both sides of the final compare,
    with the same complete named pin interface (independent of CDL order)."""
    from .lvs import _reachable_circuits

    names = {entry["cell"].upper() for entry in selected}

    def interfaces(top: Any, side: str) -> dict[str, list[str]]:
        return {
            c.name.upper(): sorted(pin.name().upper() for pin in c.each_pin())
            for c in _reachable_circuits(top.netlist(), top.name, side)[1:]
            if c.name.upper() in names
        }

    layout = interfaces(layout_top, "layout")
    reference = interfaces(reference_top, "reference")
    return {
        name
        for name in layout.keys() & reference.keys()
        if layout[name] == reference[name]
    }


def _equivalenced_cells(
    equivalent_pins: Any, compared_tops: tuple[Any, Any] | None
) -> list[str]:
    """The cells beneath the top whose applied ``hints.equivalent_pins`` let
    the compare exchange two differently named pins."""
    top = compared_tops[1].name.upper() if compared_tops else None
    return sorted(
        name
        for name, groups in (equivalent_pins or {}).items()
        if name.upper() != top
        and any(len({pin.upper() for pin in group}) > 1 for group in groups)
    )


def derive_finfet_gate_level_power(
    power_connectivity: Any,
    status: Any,
    net_correspondence: Any,
    *,
    finfet_layout: bool,
    reference_form: str,
    power_connectivity_enabled: bool,
    supply_nets: list[str],
    ungraded_cells: Iterable[dict[str, Any]] | None = None,
    abstracted_cells: list[dict[str, Any]] | None = None,
    compared_tops: tuple[Any, Any] | None = None,
    equivalent_pins: dict[str, list[list[str]]] | None = None,
) -> dict[str, Any]:
    """The ``power_connectivity`` block a FinFET gate-level compare's own
    evidence supports (issue #5757), or the input block unchanged.

    Returns the input block untouched -- the same object, with its
    ``unchecked`` reason verbatim -- unless **all** of these hold:

    * ``reference_form`` is ``"gate-level-verilog"`` on a FinFET deck
      (``finfet_layout``): this is the route whose expanded-cell compare
      carries supply connectivity, and the only one this derivation means
      anything for;
    * the block is the route's own ``unchecked`` stub (never a block some
      other path already graded);
    * ``power_connectivity_enabled`` is true -- an explicit
      ``options.power_connectivity: false`` asked for no power-connectivity
      evidence, and stays ``unchecked``;
    * the final compare ``status`` is ``"match"`` -- a failed compare
      evidences nothing;
    * the requested supply nets (``supply_nets``, the resolved
      ``options.supply_nets`` allowlist) intersected with the layout-side
      names of the matched rows of the ``compared_tops`` is non-empty
      (:func:`paired_supply_names`) -- the guard that keeps a
      trivially-matching reference (its expanded rails floating on internal
      nets under names the allowlist does not cover) from grading as a
      verified power grid, and that keeps an empty allowlist from deriving
      a verdict on no evidence at all. The intersection, not the whole
      allowlist, is what the ``match`` claims: the reason names exactly
      the supplies the compare proved.

    The derived block keeps the stub's exact key set (no new field -- the
    block's shape is a report contract), flipping ``status`` to ``"match"``
    and writing a ``reason`` that names the derivation, the paired supplies,
    and both guards that were applied.

    ``ungraded_cells`` (issue #11263) is :func:`ungraded_device_less_cells`'s
    list for the reference, read before any flatten. Remove entries for
    abstracted cells whose named interfaces survived the final comparison.
    Any remaining entry withholds the verdict and is named with all its pins.

    ``equivalent_pins`` is the applied ``hints.equivalent_pins``. A cell that
    may exchange pins has no proven connection per terminal, so it withholds
    the verdict too.
    """
    if reference_form != "gate-level-verilog" or not finfet_layout:
        return power_connectivity
    if not power_connectivity_enabled:
        return power_connectivity
    if (power_connectivity or {}).get("status") != "unchecked":
        return power_connectivity
    if status != "match":
        return power_connectivity
    tops = (compared_tops[0].name, compared_tops[1].name) if compared_tops else None
    paired_supplies = paired_supply_names(net_correspondence, supply_nets, tops=tops)
    if not paired_supplies:
        return power_connectivity
    ungraded = list(ungraded_cells or ())
    compared = set()
    if abstracted_cells and compared_tops:
        compared = _compared_macro_names(*compared_tops, abstracted_cells)
        ungraded = [
            entry for entry in ungraded if entry["cell"].upper() not in compared
        ]
    if ungraded:
        withheld = dict(power_connectivity)
        withheld["reason"] = _withheld_reason(ungraded, paired_supplies)
        return withheld

    swappable = _equivalenced_cells(equivalent_pins, compared_tops)
    if swappable:
        withheld = dict(power_connectivity)
        withheld["reason"] = (
            "reference.form is 'gate-level-verilog' on a FinFET layout.deck: the "
            "compare matched, but the derived 'match' is withheld because "
            "hints.equivalent_pins lets these cells exchange pins, so the "
            "connection of each terminal is unproven: " + ", ".join(swappable)
        )
        return withheld

    derived = dict(power_connectivity)
    derived["status"] = POWER_STATUS_MATCH
    derived["reason"] = (
        "derived from the expanded-cell compare (issue #5757): the "
        "reference's library cells were expanded to transistor-level CDL "
        "bodies whose power/ground pins take part in the ordinary compare, "
        "which matched, and the requested supply nets that paired in "
        f"net_correspondence ({', '.join(paired_supplies)}) tie the layout "
        "grid to its reference supplies -- the stub-form pin-to-net check "
        "does not apply on this route"
    )
    if compared:
        derived["reason"] = (
            "derived from the expanded-cell compare: the transistor connectivity "
            f"and all pins of the abstracted cells ({', '.join(sorted(compared))}) "
            "matched, and the requested supply nets that paired in "
            f"net_correspondence ({', '.join(paired_supplies)}) tie the layout "
            "grid to its reference supplies"
        )
    return derived

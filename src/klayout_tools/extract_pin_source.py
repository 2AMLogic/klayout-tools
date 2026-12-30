"""Declared-pin identity for a layout extracted with ``pin_source_cells``
(issue #8807).

``pin_source_cells`` (issue #1513) decides *which nets are top-level pins* by
probing only the labels drawn inside the named cell(s). The declared-pin
machinery (``declared_pins`` / ``def_pins`` / ``rename_declared_pins``) decides
*which declared name a pin is* by matching against every comma-joined label on
the promoted net -- including internal labels drawn in non-abstracted child
cells that are never pin sources. On a composed layout where two physically
separate conductors share an internal label, that mismatch reads one net as
carrying two declared names (a false ``declared_pin_short``) and one name as
matching two nets (a false duplicate-name warning).

This module carries the *selected* labels -- the texts the pin-source probe
actually reached -- per physical net, keyed by ``Net.cluster_id`` (the same key
:func:`klayout_tools.extract_pin_clusters._promoted_pin_nets_by_cluster`
groups promoted pins by), so declared-pin identity can follow them. Without
``pin_source_cells`` there is no selection and every helper here reduces to the
original joined-label match.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

from .extract_top_cell_pins import _reconcile_top_pins

if TYPE_CHECKING:
    import klayout.db as kdb

#: ``Net.cluster_id`` of a top-circuit net -> the label texts drawn inside a
#: ``pin_source_cells`` cell that probe to it.
SelectedLabels = dict[int, set[str]]

# Both messages share their tail; only the subject differs.
_DUPLICATE_SUBJECTS = {
    "declared": "declared pin name{plural} (--pins / layout.declared_pins)",
    "def": "declared DEF PINS name{plural} (--def-pins)",
}


def note_selected_label(
    selected_by_cluster: SelectedLabels, net: Any, text: str, top_name: str
) -> None:
    """Record that the ``pin_source_cells`` label ``text`` probes to ``net``.

    ``Net.cluster_id`` is only unique within one circuit, so a probe that
    lands in a circuit other than the top circuit is not recorded -- it can
    never be matched to a promoted top-level pin by cluster.
    """
    if net.circuit().name == top_name:
        selected_by_cluster.setdefault(net.cluster_id, set()).add(text)


def declared_pin_hits(
    net: Any,
    declared: Collection[str],
    selected_by_cluster: Mapping[int, Collection[str]] | None = None,
) -> set[str]:
    """The declared names ``net`` carries.

    With no ``selected_by_cluster`` (``pin_source_cells`` not given) this is
    the original any-component match against the net's comma-joined name.
    With it, a net the pin-source probe reached is identified by the selected
    labels alone -- an internal child-cell label is not a pin name, so it can
    neither short two declared names nor duplicate one -- and the same label
    drawn twice on one conductor is one name (a set). A net absent from the
    mapping reached the promoted set only because its joined name equals that
    of a probed net (the pin-source keep-list is by name); it has no selected
    label of its own, so it keeps the joined-name match.
    """
    components: Collection[str] = net.expanded_name().split(",")
    if selected_by_cluster is not None:
        components = selected_by_cluster.get(net.cluster_id, components)
    return {component for component in components if component in declared}


def duplicated_declared_pin_names(
    netlist: kdb.Netlist,
    top_name: str,
    declared: frozenset[str] | None,
    selected_by_cluster: Mapping[int, Collection[str]] | None = None,
) -> list[str]:
    """Return the sorted, de-duplicated subset of ``declared`` whose
    any-component-label match (issue #1390/#1687) hits 2+ *physically
    disconnected* nets in the top circuit's currently-promoted pins --
    issue #2000.

    ``declared_pins``/``def_pins`` demote by net *name*
    (``_reconcile_top_pins``), so when two disconnected nets happen to carry
    the identical drawn text label and that shared name is declared, both
    independently survive their own reconciliation pass: each is a
    genuinely distinct electrical node (a different ``Net.cluster_id``), not
    a duplicate reading of the same one. Demoting either would risk silently
    hiding a real split-net connectivity defect from a downstream `klt lvs`
    reference netlist -- the same trade-off `ignored_layers[]`'s own
    "extracts as multiple disconnected nets instead of one" warning
    documents for an undeclared-connectivity-layer split, a few hundred
    lines up in :func:`run_extract`. So this does not change which nets are
    promoted -- it only lets a caller see that a single declared name now
    maps to more than one promoted pin, which is otherwise invisible short
    of diffing the written ``.SUBCKT`` port list for KLayout's own
    ``$1``-suffixed disambiguation of the repeated net name.

    Call *after* the caller's own demotion pass for ``declared`` has already
    run, so this only sees nets that are still promoted pins. With
    ``pin_source_cells`` that includes the pin-source demotion, which is why
    the caller defers this check until after it and passes
    ``selected_by_cluster`` (see :func:`declared_pin_hits`).
    """
    circuit = netlist.circuit_by_name(top_name)
    if circuit is None or not declared:
        return []

    name_net_ids: dict[str, set[int]] = {}
    for pin in circuit.each_pin():
        net = circuit.net_for_pin(pin.id())
        if net is None or not net.name:
            continue
        for component in declared_pin_hits(net, declared, selected_by_cluster):
            name_net_ids.setdefault(component, set()).add(net.cluster_id)

    return sorted(name for name, ids in name_net_ids.items() if len(ids) > 1)


def duplicate_pin_warnings(
    netlist: kdb.Netlist,
    top_name: str,
    declared: frozenset[str] | None,
    *,
    kind: str,
    selected_by_cluster: Mapping[int, Collection[str]] | None = None,
) -> list[str]:
    """The issue #2000 ``warnings[]`` entry (as a 0-or-1 item list) for the
    declared names in ``declared`` that match 2+ disconnected promoted nets.

    ``kind`` is ``"declared"`` (``--pins`` / ``layout.declared_pins``) or
    ``"def"`` (``--def-pins``) and only selects the wording.
    """
    duplicated = duplicated_declared_pin_names(
        netlist, top_name, declared, selected_by_cluster
    )
    if not duplicated:
        return []
    count = len(duplicated)
    subject = _DUPLICATE_SUBJECTS[kind].format(plural="s" if count != 1 else "")
    return [
        f"{count} {subject} each matched 2+ physically disconnected nets in "
        f"the layout: {', '.join(duplicated)} -- every matching net is kept "
        "promoted (demoting one would risk hiding a genuine split-net "
        "connectivity defect from a downstream `klt lvs` reference netlist), "
        "so pin_count can exceed the declared set's size -- issue #2000"
    ]


def declared_pin_short_finding(
    before: str, hit: list[str], *, tied: bool = False
) -> dict[str, Any]:
    """The ``error``-severity ``declared_pin_short`` finding (issue #2854):
    one promoted pin net carrying 2+ declared pin names -- a short between
    interface pins, reported and never repaired (``tied``: issue #4383, the
    caller opted into ``--tie-declared-pins`` -- aliased with a zero-ohm tie
    and downgraded to a ``warning``)."""
    if tied:
        return {
            "severity": "warning",
            "code": "declared_pin_short",
            "net": before,
            "declared_pins": hit,
            "message": (
                f"promoted pin net '{before}' carries 2+ declared pin names "
                f"({', '.join(hit)}) -- tied (--tie-declared-pins): the "
                f"extracted `.SUBCKT` lists each as a port joined to "
                f"'{hit[0]}' by a zero-ohm resistor; the layout still shorts "
                "these interface pins -- issue #4383"
            ),
        }
    message = (
        f"promoted pin net '{before}' carries 2+ declared pin names "
        f"({', '.join(hit)}) -- not renamed (--rename-declared-pins reports "
        "this, never repairs it): one conductor carrying two declared "
        "interface pins is a short between interface pins, a layout defect "
        "rather than a naming artifact -- issue #2854"
    )
    return {
        "severity": "error",
        "code": "declared_pin_short",
        "net": before,
        "declared_pins": hit,
        "message": message,
    }


def _apply_declared_pins(
    netlist: kdb.Netlist,
    top_name: str,
    declared_pins: frozenset[str],
    warnings: list[str],
    *,
    report_duplicates: bool = True,
) -> None:
    """Issue #514 declared-interface reconciliation: demote every promoted
    top-circuit pin whose net carries no declared name, appending the
    resulting ``warnings``. Shared by the planar and FinFET extractors.

    ``report_duplicates=False`` withholds the issue #2000 duplicate-name
    warning: ``pin_source_cells`` demotes further after this pass, so
    :func:`_extract_netlist` reports it once that has run (issue #8807)."""
    top_circuit = netlist.circuit_by_name(top_name)
    promoted_names: set[str] = set()
    if top_circuit is not None:
        for pin in top_circuit.each_pin():
            pin_net = top_circuit.net_for_pin(pin.id())
            if pin_net is not None and pin_net.name:
                promoted_names.add(pin_net.name)

    matched_declared_pins: set[str] = set()
    non_matching_declared_pins: set[str] = set()
    for name in promoted_names:
        hit = set(name.split(",")) & declared_pins
        if hit:
            matched_declared_pins |= hit
        else:
            non_matching_declared_pins.add(name)

    demoted_by_declared_pins = _reconcile_top_pins(
        netlist, top_name, non_matching_declared_pins, demote=True
    )
    if demoted_by_declared_pins:
        joined = ", ".join(demoted_by_declared_pins)
        warnings.append(
            f"kept {len(demoted_by_declared_pins)} net(s) internal: not in "
            f"the declared pin set (--pins / layout.declared_pins) "
            f"({joined}) -- issue #514"
        )

    unmatched_declared_pins = sorted(declared_pins - matched_declared_pins)
    if unmatched_declared_pins:
        joined = ", ".join(unmatched_declared_pins)
        count = len(unmatched_declared_pins)
        plural = "s" if count != 1 else ""
        warnings.append(
            f"{count} declared pin name{plural} (--pins / "
            f"layout.declared_pins) matched no promoted net in the "
            f"layout: {joined}"
        )

    # Issue #2000: a declared name can also match *more than one*
    # promoted net -- two physically disconnected islands that happen to
    # carry the identical drawn label. Both stay pins (see
    # `_duplicated_declared_pin_names`'s own docstring for why demoting
    # either is unsafe), so `pin_count` can exceed `len(declared_pins)`
    # with no other signal short of diffing the written `.SUBCKT` port
    # list -- surface it explicitly instead.
    if report_duplicates:
        warnings.extend(
            duplicate_pin_warnings(netlist, top_name, declared_pins, kind="declared")
        )

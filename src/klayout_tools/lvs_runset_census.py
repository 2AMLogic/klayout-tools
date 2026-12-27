"""Device-class census and coverage block for the ``klayout-runset`` LVS
engine (split out of :mod:`klayout_tools.lvs_runset` to keep it under its
file-size ratchet ceiling, issue #5407)."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from ._c_stdout import read_netlist
from .coverage import build_check_coverage
from .lvs_mismatch import _mismatch
from .lvs_runset_findings import _device_label
from .lvs_runset_power import (
    POWER_CONNECTIVITY_DEFAULT,
    PowerConnectivityOptions,
    runset_power_connectivity,
)
from .lvs_runset_sg13g2_cards import folds_in_parallel, is_esd_clamp
from .lvs_runset_sg13g2_cards import sg13g2_model_name as _device_class_key

if TYPE_CHECKING:
    import klayout.db as kdb

_CardSignature = tuple[str, tuple[str, ...]]

_DEVICE_LIST_RE = re.compile(r"^\s*DEVICE_LIST\s*=\s*\[(.*?)\]", re.S | re.M)
_DEVICE_LIST_ITEM_RE = re.compile(r"""["']([^"']+)["']""")


def _deck_device_list(deck_file: str) -> set[str]:
    """Upper-cased names in the runset's ``DEVICE_LIST = [...]`` -- the
    subcircuits its SPICE reader delegate converts to devices, including ones
    it renames (sky130 ``special_nfet_01v8`` -> ``nfet_01v8``). ``set()`` when
    the deck has no such list or cannot be read.

    Lives here (issue #11284) beside its main caller, the reference-source
    census; ``lvs_runset`` re-exports it."""
    try:
        with open(deck_file, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return set()
    match = _DEVICE_LIST_RE.search(text)
    if match is None:
        return set()
    body = re.sub(r"#[^\n]*", "", match.group(1))
    return {n.upper() for n in _DEVICE_LIST_ITEM_RE.findall(body)}


def _class_census(
    netlist: kdb.Netlist | None,
) -> tuple[list[str], dict[str, int], int]:
    """``(declared_classes, instances_per_class, unnamed_instances)`` over
    every circuit. Empty-named device classes are kept out of the first two
    (an empty id is not a valid coverage identity) and counted in the third
    so :func:`_build_coverage` can report them instead of losing them."""
    declared = (
        sorted(dc.name for dc in netlist.each_device_class() if dc.name)
        if netlist
        else []
    )
    counts: dict[str, int] = {}
    unnamed = 0
    if netlist is not None:
        for circuit in netlist.each_circuit():
            for device in circuit.each_device():
                cls = device.device_class().name
                if not cls:
                    unnamed += 1
                    continue
                counts[cls] = counts.get(cls, 0) + 1
    return declared, counts, unnamed


def _empty_extraction_verdict(
    l2n: Any,
    reference_path: str | None,
    power: PowerConnectivityOptions = POWER_CONNECTIVITY_DEFAULT,
) -> dict[str, Any]:
    """Verdict for a db with no cross-reference whose extracted netlist holds no
    devices: the runset recognized nothing, so its compare step never ran. The
    layout side is empty and every reference device is an unmatched
    ``device.unmatched`` finding (issue #4081). The reference netlist is the
    one stored in the db when present, else ``reference_path`` parsed as SPICE,
    its reader diagnostics forwarded to stderr (issue #9083), or ``{}`` when
    none can be obtained. ``power`` is ``options.power_connectivity`` resolved
    (issues #9021, #9022) and shapes the ``power_connectivity`` block."""
    import klayout.db as kdb

    from .lvs_runset import CATEGORY_NO_DEVICES, STATUS_INCONCLUSIVE, STATUS_MISMATCH

    reference = getattr(l2n, "reference", None)
    if reference is None and reference_path:
        try:
            reference = kdb.Netlist()
            read_netlist(reference, reference_path, kdb.NetlistSpiceReader())
        except Exception:
            return {}
    if reference is None:
        return {}

    layout_declared, layout_counts, layout_unnamed = _class_census(l2n.netlist())
    ref_declared, ref_counts, ref_unnamed = _class_census(reference)
    mismatches: list[dict[str, Any]] = []
    for circuit in reference.each_circuit():
        cname = {"layout": None, "reference": circuit.name}
        for device in circuit.each_device():
            cls = device.device_class().name
            mismatches.append(
                _mismatch(
                    "device.unmatched",
                    "error",
                    f"reference device '{_device_label(device)}' (class "
                    f"'{cls}') has no counterpart: the runset extracted no "
                    "devices from the layout",
                    "reference",
                    device={
                        "layout": None,
                        "reference": _device_label(device),
                        "class": cls,
                    },
                    circuit=cname,
                )
            )
    nothing = not ref_counts
    if nothing:
        mismatches.append(
            _mismatch(
                CATEGORY_NO_DEVICES,
                "error",
                "the runset recognized no devices on either side -- an "
                "empty compare is not a verdict",
                "both",
            )
        )
    top_circuits = list(reference.top_circuits())
    layout_netlist = l2n.netlist()
    layout_tops = list(layout_netlist.top_circuits()) if layout_netlist else []
    return {
        "status": STATUS_INCONCLUSIVE if nothing else STATUS_MISMATCH,
        "mismatches": mismatches,
        "power_connectivity": runset_power_connectivity(
            layout_netlist, power.enabled, power.expected_nets, power.domains
        ),
        "coverage": _build_coverage(
            layout_declared,
            ref_declared,
            layout_counts,
            ref_counts,
            layout_unnamed + ref_unnamed,
        ),
        "device_census": {"layout": layout_counts, "reference": ref_counts},
        "counts": {
            "nets": {"layout": 0, "reference": 0, "matched": 0},
            "devices": {
                "layout": 0,
                "reference": sum(ref_counts.values()),
                "matched": 0,
            },
            "pins": {"layout": 0, "reference": 0, "matched": 0},
        },
        "net_correspondence": [],
        "top": layout_tops[0].name if layout_tops else None,
        "reference_top": top_circuits[0].name if top_circuits else None,
    }


def _deck_combines_reference_devices(
    deck_file: str | None, deck_vars: dict[str, str] | None
) -> bool:
    """Whether the runset folds duplicate parallel devices of the *reference*
    into one multiplied device before it compares (issue #9753).

    Only the SG13G2-family decks are modelled: ``sg13g2.lvs`` and
    ``sg13cmos5l.lvs`` run ``Netlist#simplify`` (whose ``combine_devices``
    is the part that changes a device count) on the schematic unless
    ``no_simplify`` is ``true``, and run ``combine_devices`` on it when the
    ``combine_devices`` variable is ``true``. Their ``bool_check?`` reads a
    variable as ``to_s.downcase == 'true'``, which is mirrored here. Any
    other deck is reported as not combining, so its source census stays the
    plain one-count-per-card evidence (fail closed)."""
    if not deck_file:
        return False
    from .lvs_runset_reference import is_sg13g2_runset

    if not is_sg13g2_runset(deck_file):
        return False

    def flag(name: str) -> bool:
        return str((deck_vars or {}).get(name, "")).lower() == "true"

    return not flag("no_simplify") or flag("combine_devices")


def _card_signatures(
    reference_path: str,
) -> dict[tuple[str, str], _CardSignature | None]:
    """Map each ``(circuit, card name)`` to the card's element letter
    and its sorted, lower-cased ``key=value`` tokens. Store ``None``
    where two cards share one name.

    The reader drops what a card carries beyond its class's parameters (a
    valueless ``C``/``R``/``L`` card keeps no ``w``/``l``/``m``, a generic RF
    class none at all), so the netlist alone cannot tell two unit cards from
    two different ones. The census reader names a device after its whole card,
    element letter included (``C1a`` -> ``C1A``), so ``M1`` and ``C1`` stay
    apart (issue #11168), and a flat file's circuit ``.TOP``. A card read some
    other way is simply absent, and an absent card is never folded: this
    lookup can only make the census stricter, never looser."""
    try:
        with open(reference_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return {}
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("+") and lines:
            lines[-1] += " " + line[1:]
        elif line and not line.startswith("*"):
            lines.append(line)
    scope, outer = ".TOP", []
    cards: dict[tuple[str, str], _CardSignature | None] = {}
    for line in lines:
        words = line.split()
        head = words[0].lower()
        if head == ".subckt" and len(words) > 1:
            outer.append(scope)
            scope = words[1].upper()
        elif head.startswith(".ends"):
            scope = outer.pop() if outer else ".TOP"
        elif head[0].isalpha() and head[0] != "x":
            key = (scope, words[0].upper())
            tokens = tuple(sorted(w.lower() for w in words[1:] if "=" in w))
            cards[key] = None if key in cards else (head[0].upper(), tokens)
    return cards


def _parallel_unit_key(
    device: Any, cards: dict[tuple[str, str], _CardSignature | None]
) -> tuple[Any, ...] | None:
    """What makes ``device`` a duplicate of another card in its circuit:
    the device class, the net on every terminal, every parameter the reader
    kept and the card's own ``key=value`` tokens (:func:`_card_signatures`).
    The two terminals of a resistor, capacitor or inductor are
    interchangeable, so their nets are ordered. ``None`` -- never a duplicate
    -- when a terminal is unconnected (two floating terminals share no net)
    or when the card cannot be looked up. Of the generic classes, only native
    three-terminal ``D`` models are combined by the deck, and not ``isolbox``,
    whose class turns parallel combination off (issue #9821)."""
    import klayout.db as kdb

    card = cards.get((device.circuit().name, str(device.name or "").upper()))
    if card is None:
        return None
    element, tokens = card
    device_class = device.device_class()
    terminals = device_class.terminal_definitions()
    if type(device_class) is kdb.DeviceClass and not (
        is_esd_clamp(element, device_class.name, terminals)
        and folds_in_parallel(device_class.name)
    ):
        return None
    nets: list[str] = []
    for terminal in terminals:
        net = device.net_for_terminal(terminal.id())
        if net is None:
            return None
        nets.append(net.expanded_name())
    symmetric = (
        kdb.DeviceClassResistor,
        kdb.DeviceClassCapacitor,
        kdb.DeviceClassInductor,
    )
    if isinstance(device_class, symmetric):
        nets[:2] = sorted(nets[:2])
    parameters = tuple(
        device.parameter(definition.id())
        for definition in device_class.parameter_definitions()
    )
    return (device_class.name, tuple(nets), parameters, tokens)


def _count_devices(
    circuit: Any,
    class_key: Callable[[str], str],
    cards: dict[tuple[str, str], _CardSignature | None] | None,
    counts: dict[str, int],
) -> None:
    """Add one count per device of ``circuit`` to ``counts``, keyed by
    ``class_key`` of its device class. With ``cards`` (the deck folds its
    reference, :func:`_deck_combines_reference_devices`) a device identical to
    an earlier one in the circuit under :func:`_parallel_unit_key` adds none."""
    seen: set[tuple[Any, ...]] = set()
    for device in circuit.each_device():
        name = class_key(str(device.device_class().name or ""))
        if not name:
            continue
        key = _parallel_unit_key(device, cards) if cards is not None else None
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        counts[name] = counts.get(name, 0) + 1


def _reference_source_census(
    reference_path: str | None,
    deck_file: str | None,
    *,
    subcircuit_counts: dict[str, int] | None = None,
    deck_vars: dict[str, str] | None = None,
) -> dict[str, int] | None:
    """Positive reference-side evidence for issue #6902: instance counts
    keyed by upper-cased name over the reference *source* netlist, re-read
    with the plain SPICE reader (hierarchy intact, no deck delegate; for
    ``sg13g2.lvs`` the one that also keeps its valueless ``R``/``C``/``L``
    cards, :func:`.lvs_runset_reference.reference_spice_reader`), one
    count per card per circuit definition -- the same per-definition unit
    :func:`_class_census` counts. When requested, ``subcircuit_counts``
    records the subset of these cards seen as subcircuit calls.

    Duplicate parallel cards are folded the way the runset folds them (issue
    #9753): when :func:`_deck_combines_reference_devices` says the deck
    combines its reference, N cards identical under :func:`_parallel_unit_key`
    count once, as the one multiplied device the runset made of them does in
    ``device_census.reference``. Without it ``reference_source`` sits above
    ``reference`` by exactly the folded cards and a matching report is refused
    as an unrecognised device. The fold is deliberately narrower than the
    runset's: KLayout's own combiners also merge series chains and cards that
    differ in a parameter, which IHP's resistor and MIM-cap combiners leave
    apart, and crediting those would count fewer source cards than the runset
    keeps. It never changes the netlist either, so a call to a subcircuit
    nothing defines -- the card this census exists to show was lost (issue
    #7836) -- stays counted; ``Netlist#simplify`` would purge it. Cards are
    told apart by their own ``key=value`` tokens as well as by the netlist,
    as the reader keeps no ``w``/``l``/``m`` of a valueless ``C``/``R``/``L``
    card and no parameter at all of a generic RF class.

    In scope, exactly the cards the runset's reader delegate is responsible
    for keeping:

    - a subcircuit call whose callee (upper-cased) is in the deck's
      ``DEVICE_LIST`` -- the subcircuits the delegate converts to devices
      (including calls that the pinned reader renames);
    - every device card the plain reader keeps (``M``/``Q``/``D``/``C``/
      ``R``/``L``...), keyed by its device-class name -- for modelled cards
      that is the model string, as written, a CDL ``$[model]`` wrapper
      folded into the model (:func:`_device_class_key`).

    ``None`` when the reference cannot be re-read: a report without this
    evidence cannot prove the delegate kept every reference device, and the
    grader fails closed on it."""
    if not reference_path or not deck_file:
        return None
    import klayout.db as kdb

    from .lvs_runset_reference import is_sg13g2_runset, reference_spice_reader

    netlist = kdb.Netlist()
    try:
        reader = reference_spice_reader(deck_file, card_names=True)
        read_netlist(netlist, reference_path, reader)
    except Exception:
        return None
    fold = _deck_combines_reference_devices(deck_file, deck_vars)
    cards = _card_signatures(reference_path) if fold else None
    device_list = _deck_device_list(deck_file)
    class_key = _device_class_key if is_sg13g2_runset(deck_file) else str.upper
    counts: dict[str, int] = {}
    for circuit in netlist.each_circuit():
        for subcircuit in circuit.each_subcircuit():
            # ``circuit_ref`` is a method in some klayout bindings and a
            # property in others; accept either. A callee the plain reader
            # could not resolve becomes a placeholder circuit whose name
            # carries the call's parameters (``NAME(PARAM=..,..)``) -- the
            # callee is the part before the first ``(``.
            circuit_ref = subcircuit.circuit_ref
            callee = circuit_ref() if callable(circuit_ref) else circuit_ref
            name = str(getattr(callee, "name", "") or "")
            name = name.split("(", 1)[0].strip().upper()
            if name in device_list:
                if subcircuit_counts is not None:
                    subcircuit_counts[name] = subcircuit_counts.get(name, 0) + 1
                counts[name] = counts.get(name, 0) + 1
        _count_devices(circuit, class_key, cards, counts)
    return dict(sorted(counts.items()))


def _attach_reference_source(
    verdict: dict[str, Any],
    reference_path: str | None,
    deck_file: str | None,
    deck_vars: dict[str, str] | None = None,
) -> None:
    """Attach :func:`_reference_source_census` to a verdict's
    ``device_census`` as ``reference_source`` (issue #6902). A one-call
    helper so ``lvs_runset`` stays at its file-size ceiling."""
    subcircuits: dict[str, int] = {}
    counts = _reference_source_census(
        reference_path,
        deck_file,
        subcircuit_counts=subcircuits,
        deck_vars=deck_vars,
    )
    census = verdict["device_census"]
    census["reference_source"] = counts
    if counts is not None:
        census["reference_source_subcircuits"] = subcircuits


def nothing_compared(hierarchical: bool = False) -> dict[str, Any]:
    """The ``coverage.no_devices_recognized`` error of an empty compare: the
    runset recognized no device on either side -- and, for a gate-level
    Verilog reference (issue #11284), paired no cell instance either. Built
    here, beside :func:`_build_coverage`: ``lvs_runset``'s file-size ratchet
    admits no growth."""
    from .lvs_runset import CATEGORY_NO_DEVICES

    what = "paired no cell instance and " if hierarchical else ""
    return _mismatch(
        CATEGORY_NO_DEVICES,
        "error",
        f"the runset {what}recognized no devices on either side -- an empty "
        "compare is not a verdict",
        "both",
    )


def _build_coverage(
    layout_declared: list[str],
    ref_declared: list[str],
    layout_counts: dict[str, int],
    ref_counts: dict[str, int],
    unnamed_instances: int = 0,
    compared_cells: Sequence[str] = (),
) -> dict[str, Any]:
    """The runset's ``coverage`` block over the device classes both sides
    declare and recognize. ``compared_cells`` (issue #11284) adds the library
    cell types whose instances a gate-level Verilog reference had compared:
    they are checked work in their own right, listed again under
    ``compared_cell_types`` so the device lists keep their meaning."""
    recognized = sorted(set(layout_counts) | set(ref_counts))
    not_recognized = sorted(
        c for c in set(layout_declared) | set(ref_declared) if c not in recognized
    )
    skipped = [{"id": c, "reason": "declared_not_recognized"} for c in not_recognized]
    if unnamed_instances:
        skipped.append({"id": "<unnamed>", "reason": "unnamed_device_class"})
    coverage = build_check_coverage(
        checked=sorted({*recognized, *compared_cells}), skipped=skipped
    )
    if compared_cells:
        coverage["compared_cell_types"] = sorted(compared_cells)
    if unnamed_instances:
        coverage["unnamed_device_instances"] = unnamed_instances
    coverage["declared_device_classes"] = {
        "layout": layout_declared,
        "reference": ref_declared,
    }
    coverage["recognized_device_classes"] = {
        "layout": sorted(layout_counts),
        "reference": sorted(ref_counts),
    }
    coverage["declared_not_recognized"] = not_recognized
    return coverage

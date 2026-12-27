"""Per-pair mismatch findings for the ``klayout-runset`` LVS engine
(split out of :mod:`klayout_tools.lvs_runset` to keep it under its
file-size ratchet ceiling, issue #5664 -- same shape as the census split,
issue #5407).

``_circuit_findings`` walks one circuit pair of the cross-reference and
delegates to the per-kind ``_device_findings`` / ``_net_findings`` /
``_pin_findings``; the labels and the ``Match``/``MatchWithWarning`` pair
grade live here too, as do ``_net_correspondence`` (moved for #8560),
``_first_circuit_name`` (moved for #9438) and ``top_pin_coverage`` (added
for #9438: the compared top pair's own pin counts, the trigger of the
zero-layout-pin disclosure in :mod:`klayout_tools.lvs_runset_label_layers`).
The final verdict (``read_lvsdb_verdict``) stays in
:mod:`klayout_tools.lvs_runset`, which imports this module at module scope;
this module never imports that one at module scope (``_circuit_findings``
pulls ``CATEGORY_RUNSET_INCOMPLETE`` from it lazily, mirroring the
deferred-import discipline of ``lvs_mismatch.py``).
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from .lvs_base import CATEGORY_DEVICE_CONNECTIVITY, CATEGORY_DEVICE_PROPERTY, LvsError
from .lvs_mismatch import _mismatch
from .netlist_digest import header_port_tokens
from .netlist_normalize_scan import read_subckt_headers, spice_name_key

if TYPE_CHECKING:
    import klayout.db as kdb


def _status_name(status: Any) -> str:
    """Stable name of a ``NetlistCrossReference.Status`` value."""
    return str(status)


def _name(obj: Any) -> str | None:
    if obj is None:
        return None
    name = getattr(obj, "name", None)
    if callable(name):
        name = name()
    if name:
        return str(name)
    return None


def _net_label(net: Any) -> str | None:
    if net is None:
        return None
    return _name(net) or f"${net.cluster_id}"


def _device_label(device: Any) -> str | None:
    if device is None:
        return None
    return _name(device) or str(device.id())


def _device_params(device: Any) -> dict[str, float]:
    cls = device.device_class()
    return {
        p.name: device.parameter(p.id())
        for p in cls.parameter_definitions()
        if p.is_primary
    }


def _ok_statuses() -> tuple[Any, Any]:
    import klayout.db as kdb

    x = kdb.NetlistCrossReference
    return (x.Match, x.MatchWithWarning)


def _paired_ok(pair: Any) -> bool:
    return (
        pair.first() is not None
        and pair.second() is not None
        and pair.status() in _ok_statuses()
    )


def _device_matched(pair: Any) -> bool:
    """Devices only: a pair the compare graded a clean ``Match``. KLayout
    grades a device pair ``MatchWithWarning`` when connectivity pairs the two
    devices but their parameters (outside the tolerance the runset declares
    for the class) or their device classes differ -- a difference to report,
    not a match (issue #10564). Nets and pins keep :func:`_paired_ok`."""
    import klayout.db as kdb

    return _paired_ok(pair) and pair.status() == kdb.NetlistCrossReference.Match


def _pair_counts(xref: Any) -> dict[str, dict[str, int]]:
    """The report's ``counts`` over every circuit pair of the cross-reference:
    per kind, how many pairs each side has and how many are a ``Match`` (for
    devices a clean one, :func:`_device_matched`).

    Moved here from :mod:`klayout_tools.lvs_runset` for issue #9316 -- beside
    the :func:`_paired_ok` it grades with, as :func:`_net_correspondence` was
    for #8560 -- because that module's file-size ratchet admits no growth."""
    counts = {
        k: {"layout": 0, "reference": 0, "matched": 0}
        for k in ("nets", "devices", "pins")
    }
    for cp in xref.each_circuit_pair():
        for key, pairs, matched in (
            ("nets", xref.each_net_pair(cp), _paired_ok),
            ("devices", xref.each_device_pair(cp), _device_matched),
            ("pins", xref.each_pin_pair(cp), _paired_ok),
        ):
            bucket = counts[key]
            for pair in pairs:
                bucket["layout"] += pair.first() is not None
                bucket["reference"] += pair.second() is not None
                bucket["matched"] += matched(pair)
    return counts


def paired_subcircuit_cells(xref: Any) -> list[str]:
    """Issue #11284: the sorted cell types (circuit names) of every subcircuit
    pair the compare matched -- the work a gate-level Verilog reference has
    the runset compare, since both sides describe each library cell as a
    pin-only stub and neither carries a device. ``[]`` when no instance was
    paired."""
    cells: set[str] = set()
    for cp in xref.each_circuit_pair():
        for pair in xref.each_subcircuit_pair(cp):
            first = pair.first()
            if first is None or not _paired_ok(pair):
                continue
            # ``circuit_ref`` is a method in some bindings, a property in others.
            ref = first.circuit_ref
            name = _name(ref() if callable(ref) else ref)
            if name:
                cells.add(name)
    return sorted(cells)


def _first_circuit_name(xref: Any, side: str) -> str | None:
    """Name of the first top circuit on the given side of the comparison.
    Moved from :mod:`klayout_tools.lvs_runset` for issue #9438 -- the same
    file-size-ratchet reason as :func:`_pair_counts` -- beside
    :func:`top_pin_coverage`, which keys on that circuit."""
    netlist = xref.netlist_a() if side == "first" else xref.netlist_b()
    tops = list(netlist.top_circuits()) if netlist is not None else []
    return tops[0].name if tops else None


def top_pin_coverage(xref: Any, layout_top: str | None) -> dict[str, int] | None:
    """Issue #9438: ``{"layout": n, "reference": m}`` -- the pin counts of
    the compared circuit pair whose layout circuit is ``layout_top``, or
    ``None`` when that circuit is not paired on both sides (an unpaired
    circuit's ``topology`` finding then already explains the report, and a
    text-layer disclosure would misattribute it). The top's own interface is
    what the runset's strict-port check grades; ``counts.pins`` sums every
    circuit pair, so a pinless top under a hierarchy whose children carry
    pins would otherwise read as covered."""
    if layout_top is None:
        return None
    for cp in xref.each_circuit_pair():
        first, second = cp.first(), cp.second()
        if first is None or second is None or first.name != layout_top:
            continue
        return {"layout": first.pin_count(), "reference": second.pin_count()}
    return None


def _graded_difference(d1: Any, d2: Any, details: dict[str, Any]) -> str:
    """What to say about a device pair graded ``MatchWithWarning`` (issue
    #10564). The grade is the compare's, so a value inside the runset's
    tolerance never gets here; the database does not keep that tolerance, so
    the parameters named are the primary ones whose stored values differ.
    Class names that differ are added to ``details``."""
    what = "parameters"
    layout_class, reference_class = d1.device_class().name, d2.device_class().name
    if layout_class != reference_class:
        what = f"device classes ('{layout_class}' / '{reference_class}') or parameters"
        details.update(layout_class=layout_class, reference_class=reference_class)
    layout, reference = details["layout_parameters"], details["reference_parameters"]
    differing = sorted(
        name
        for name in layout.keys() | reference.keys()
        if layout.get(name) != reference.get(name)
    )
    named = (
        f" (primary parameter values differ: {', '.join(differing)})"
        if differing
        else ""
    )
    return f"were paired by connectivity but their {what} do not compare equal{named}"


def _device_findings(xref: Any, cp: Any, cname: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for dp in xref.each_device_pair(cp):
        d1, d2 = dp.first(), dp.second()
        if _device_matched(dp):
            continue
        dev = d1 if d1 is not None else d2
        dev_echo = {
            "layout": _device_label(d1),
            "reference": _device_label(d2),
            "class": dev.device_class().name,
        }
        if d1 is None or d2 is None:
            side = "reference" if d1 is None else "layout"
            out.append(
                _mismatch(
                    "device.unmatched",
                    "error",
                    f"{side} device '{_device_label(dev)}' (class "
                    f"'{dev.device_class().name}') has no counterpart",
                    side,
                    device=dev_echo,
                    circuit=cname,
                )
            )
        else:
            layout_params = _device_params(d1)
            reference_params = _device_params(d2)
            details = {
                "layout_parameters": layout_params,
                "reference_parameters": reference_params,
            }
            category = CATEGORY_DEVICE_PROPERTY
            reason = "were paired but do not compare equal"
            if _paired_ok(dp):  # MatchWithWarning: a clean Match was skipped above
                reason = _graded_difference(d1, d2, details)
            elif layout_params == reference_params:
                category = CATEGORY_DEVICE_CONNECTIVITY
                reason = "were paired but their terminal connectivity differs"
            out.append(
                _mismatch(
                    category,
                    "error",
                    f"devices '{_device_label(d1)}' / '{_device_label(d2)}' {reason}",
                    "both",
                    device=dev_echo,
                    details=details,
                    circuit=cname,
                )
            )
    return out


def _net_findings(
    xref: Any, cp: Any, cname: dict[str, Any], signal_only: bool = False
) -> list[dict[str, Any]]:
    """``net.unmatched`` findings for one circuit pair. ``signal_only`` (a
    gate-level Verilog reference, issue #11284) discloses as a *warning* a
    one-sided net pair the runset's own compare graded matched -- the layout's
    supply rails, which a signal-only reference never carries -- instead of
    letting it veto the runset's verdict, as #5664 does for pins."""
    out = []
    for np_ in xref.each_net_pair(cp):
        n1, n2 = np_.first(), np_.second()
        if _paired_ok(np_):
            continue
        side = (
            "both"
            if n1 is not None and n2 is not None
            else ("reference" if n1 is None else "layout")
        )
        tolerated = signal_only and side != "both" and np_.status() in _ok_statuses()
        label = _net_label(n2 if n1 is None else n1)
        what = (
            f"nets '{_net_label(n1)}' / '{_net_label(n2)}' were paired but "
            "their connectivity differs"
            if side == "both"
            else f"{side} net '{label}' has no counterpart"
        )
        if tolerated:
            what += (
                f", but the runset's own compare graded the net pair matched "
                f"({_status_name(np_.status())}): a signal-only reference "
                "carries no supply net"
            )
        out.append(
            _mismatch(
                "net.unmatched",
                "warning" if tolerated else "error",
                what,
                side,
                net={"layout": _net_label(n1), "reference": _net_label(n2)},
                circuit=cname,
            )
        )
    return out


def _declared_pins(path: str, reference_top: str) -> list[str]:
    """Read one name per declared terminal before the deck synthesizes pins."""
    import klayout.db as kdb

    reader = kdb.NetlistSpiceReaderDelegate()
    try:
        tokens = header_port_tokens(read_subckt_headers(path), reference_top, reader)
    except ValueError as exc:
        raise LvsError(f"could not parse reference netlist '{path}': {exc}") from exc
    if tokens is None:
        if reference_top == ".TOP":  # KLayout's implicit top has no port declaration.
            return []
        raise LvsError(
            f"could not locate the pin declaration for reference top '{reference_top}'"
        )
    return [reader.translate_net_name(spice_name_key(token)) for token in tokens]


def _missing_top_pin(
    cname: dict[str, Any], reference: str, layout: str | None
) -> dict[str, Any]:
    return _mismatch(
        "pin.unmatched",
        "error",
        f"declared pin '{reference}' of reference top '{cname['reference']}' "
        "has no matched layout pin",
        "reference" if layout is None else "both",
        net={"layout": layout, "reference": reference},
        circuit=cname,
    )


def _pin_findings(
    xref: Any, cp: Any, cname: dict[str, Any], required: list[str] | None = None
) -> list[dict[str, Any]]:
    out = []
    unseen = Counter(required or ())
    for pp in xref.each_pin_pair(cp):
        p1, p2 = pp.first(), pp.second()
        ref_name = _name(p2)
        if ref_name is not None and unseen[ref_name] > 0:
            unseen[ref_name] -= 1
            if not _paired_ok(pp):
                out.append(_missing_top_pin(cname, ref_name, _name(p1)))
            continue
        if _paired_ok(pp):
            continue
        side = (
            "both"
            if p1 is not None and p2 is not None
            else ("reference" if p1 is None else "layout")
        )
        # #5664: a pair KLayout's comparer graded Match/MatchWithWarning whose
        # missing side merely means the layout pin is unlabelled (not
        # mismatched) is disclosed as a warning, so it cannot veto the
        # runset's own PASS verdict.
        warn = side != "both" and pp.status() in _ok_statuses()
        what = f"pin '{_name(p1) or _name(p2)}' of circuit '{cname['layout']}' " + (
            "is not matched"
            if not warn
            else f"is present only on the {side} side, but the runset's "
            f"own compare graded the pin pair matched "
            f"({_status_name(pp.status())})"
        )
        out.append(
            _mismatch(
                "pin.unmatched",
                "warning" if warn else "error",
                what,
                side,
                net={"layout": _name(p1), "reference": ref_name},
                circuit=cname,
            )
        )
    # A deck may also drop a declared pin before writing its reference netlist.
    out.extend(_missing_top_pin(cname, pin, None) for pin in sorted(unseen.elements()))
    return out


def _circuit_findings(
    xref: Any,
    cp: Any,
    pin_reference_path: str | None = None,
    signal_only: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Findings for one circuit pair and whether the runset left it
    uncompared. ``signal_only`` grades a gate-level reference's one-sided
    net pairs (:func:`_net_findings`)."""
    import klayout.db as kdb

    from .lvs_runset import CATEGORY_RUNSET_INCOMPLETE

    x = kdb.NetlistCrossReference
    first, second = cp.first(), cp.second()
    cname = {"layout": _name(first), "reference": _name(second)}
    status = cp.status()
    if first is None or second is None:
        side = "layout" if second is None else "reference"
        return [
            _mismatch(
                "topology",
                "error",
                f"circuit '{cname[side]}' exists only on the {side} side",
                side,
                circuit=cname,
            )
        ], False
    if status in (x.Skipped, x.None_):
        return [
            _mismatch(
                CATEGORY_RUNSET_INCOMPLETE,
                "error",
                f"circuit '{cname['layout']}' was not compared by the runset "
                f"(status {_status_name(status)})",
                "both",
                circuit=cname,
            )
        ], True
    required = (
        _declared_pins(pin_reference_path, second.name) if pin_reference_path else None
    )
    found = (
        _device_findings(xref, cp, cname)
        + _net_findings(xref, cp, cname, signal_only)
        + _pin_findings(xref, cp, cname, required)
    )
    if (
        not any(f["severity"] == "error" for f in found)
        and status not in _ok_statuses()
    ):
        # The circuit's own status says no-match but no finer-grained pair
        # explains it: still a mismatch, and say so.
        found.append(
            _mismatch(
                "topology",
                "error",
                f"circuit '{cname['layout']}' does not match (status "
                f"{_status_name(status)}) with no finer-grained pair "
                "reporting why",
                "both",
                circuit=cname,
            )
        )
    return found, False


def _classify(
    xref: kdb.NetlistCrossReference,
    layout_top: str | None = None,
    pin_reference_path: str | None = None,
    signal_only: bool = False,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Walk the cross-reference. Returns ``(mismatches, any_error,
    any_not_compared)``; ``signal_only`` grades a gate-level reference's
    one-sided net pairs as warnings."""
    from .lvs_runset import CATEGORY_RUNSET_INCOMPLETE

    mismatches: list[dict[str, Any]] = []
    not_compared = False
    for cp in xref.each_circuit_pair():
        check_top = pin_reference_path and _name(cp.first()) == layout_top
        found, skipped = _circuit_findings(
            xref, cp, pin_reference_path if check_top else None, signal_only
        )
        mismatches.extend(found)
        not_compared = not_compared or skipped
    any_error = any(
        m["severity"] == "error" and m["category"] != CATEGORY_RUNSET_INCOMPLETE
        for m in mismatches
    )
    return mismatches, any_error, not_compared


def _net_correspondence(xref: Any) -> list[dict[str, Any]]:
    """Every net the runset's compare paired successfully, in ``klt lvs``'s
    documented ``net_correspondence[]`` shape (issue #2870).
    Item 11's LVS half proves a supply "took part in the compare" by finding
    it paired here (``signoff_power_delivery._lvs_reference_carries_supplies``),
    so this lists only *matched* nets -- same rule as the curated engine's
    ``_build_net_correspondence``. Deduplicated on ``(circuit, layout,
    reference)`` and sorted for a deterministic report."""
    from .lvs import _name_or_none

    rows: dict[tuple[str, str | None, str | None], dict[str, Any]] = {}
    for cp in xref.each_circuit_pair():
        circuit = cp.first() if cp.first() is not None else cp.second()
        scope = circuit.name if circuit is not None else ""
        for pair in xref.each_net_pair(cp):
            if not _paired_ok(pair):
                continue
            layout_net = pair.first()
            key = (scope, _name_or_none(layout_net), _name_or_none(pair.second()))
            rows.setdefault(
                key,
                {
                    "layout": key[1],
                    "reference": key[2],
                    "pin": bool(layout_net.pin_count() > 0),
                },
            )
    return sorted(
        rows.values(), key=lambda r: (r["reference"] or "", r["layout"] or "")
    )

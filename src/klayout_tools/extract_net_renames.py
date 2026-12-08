"""Post-extraction net-rename passes and their report prose (issue #9334).

Two passes rename nets after ``klt extract`` has built its netlist and before
anything reads a net name, so ``nets[]``, the parasitics passes, the SPEF
writer and the written netlist all see one spelling:

- the hierarchical-name rewrite's ``warnings[]`` prose (issue #2145; moved
  here verbatim from ``extract.py`` when the file-size ratchet needed room
  for the second pass -- ``_rewrite_dotted_net_names`` itself, which tests
  import from ``klayout_tools.extract``, stays there);
- reference net names from a verified LVS correspondence (issue #9334).

``klt extract`` names an unlabelled net after the labels and devices around
it, and KLayout's own ``$N`` placeholder otherwise; neither spelling is a
contract across a layout regeneration (#1063). ``klt lvs`` *proves* which
layout net is which reference net (``net_correspondence[]``), so ``klt
extract --net-names-from-lvs <report.json>`` replays that pairing onto the
extraction: every net the correspondence covers is renamed to its reference
name, and every other net keeps today's name.

That pass is fail-closed. A report that does not describe this extraction --
a layout net it cannot find, one reference name claimed by two nets, a
non-match verdict -- is an :class:`ExtractError` with a documented ``code``,
never a partial or guessed rename: the silent mis-wiring this issue exists
to end was caused by exactly such a stale input applying without complaint.

A valid report that renames nothing is the one case that would still pass
silently, so it does not (issue #9371): the run succeeds, and
:func:`lvs_net_names_warnings` turns its zero ``renamed_count`` into one
``warnings[]`` entry naming the ``unapplied`` tallies.

Several nets can share one display name -- every sibling copy of an
instanced sub-circuit's ``y`` pin (issue #1540). A row names one of them by
its ``layout_structural_id``, the attachment list ``klt lvs`` read off the
net itself (issue #9342), and the pass renames the sibling wired that way.
Where that leaves the pairing open -- no identity in the report, siblings
wired identically, a net with no device terminal -- the name is refused
(:data:`LVS_NET_AMBIGUOUS`) rather than guessed; distinct labels, or
``--def-net-names``, give the layout side unique names first.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._digest import sha256_file
from .extract_base import (
    SPICE_HIERARCHY_SEPARATOR,
    ExtractError,
    net_attachment_id,
    spice_safe_net_name,
)

if TYPE_CHECKING:
    import klayout.db as kdb

#: ``error.code`` of a report that cannot be used at all: missing, not a
#: file, not JSON, not a ``klt lvs`` report, or one from an engine that
#: records no correspondence.
LVS_REPORT_UNREADABLE = "lvs_report_unreadable"

#: ``error.code`` of a report whose ``status`` is not ``"match"``.
LVS_REPORT_NOT_MATCHED = "lvs_report_not_matched"

#: ``error.code`` for a row naming a layout net this extraction does not have.
LVS_NET_UNKNOWN = "lvs_report_net_unknown"

#: ``error.code`` for a layout name the rows cannot be attributed to one net.
LVS_NET_AMBIGUOUS = "lvs_report_net_ambiguous"

#: ``error.code`` for a rename that would leave two nets with one name.
LVS_NET_CONFLICT = "lvs_report_net_conflict"

#: The only ``status`` whose correspondence is a verified pairing.
LVS_MATCH_STATUS = "match"

#: The engine whose reports carry no correspondence at all (``docs/cli/lvs.md``).
_LVS_ENGINE_WITHOUT_CORRESPONDENCE = "netgen"

#: How many ``from -> to`` renames the report block spells out before the
#: count alone -- the "show a handful, count the rest" shape ``--def-net-names``
#: and the dotted-name rewrite's own ``warnings[]`` entry already use.
LVS_NET_NAMES_SAMPLE = 5


@dataclass(frozen=True)
class LvsNetNames:
    """A ``klt lvs`` report as the rename pass consumes it: its
    ``net_correspondence[]`` rows (unvalidated beyond being objects with
    ``layout``/``reference`` keys) and the SHA-256 of the report file, so a
    committed extraction can say which LVS report named its nets."""

    rows: tuple[dict[str, Any], ...]
    report_sha256: str | None


def load_lvs_net_names(report_path: str | None) -> LvsNetNames | None:
    """Read the ``klt lvs --format json`` report at ``report_path`` for
    ``klt extract --net-names-from-lvs``, or return ``None`` when no path
    was given (the default, byte-identical to a run predating the flag).

    Every failure is an :class:`ExtractError` with a documented ``code``, so
    a caller can tell an unusable file (:data:`LVS_REPORT_UNREADABLE`) from
    a layout LVS did not verify (:data:`LVS_REPORT_NOT_MATCHED`). Reading and
    checking the report *before* the extraction runs keeps a bad input from
    costing a whole layout's extraction time first.
    """
    if report_path is None:
        return None
    unreadable = f"--net-names-from-lvs: LVS report '{report_path}'"
    if not os.path.exists(report_path):
        raise ExtractError(f"{unreadable} was not found", code=LVS_REPORT_UNREADABLE)
    if os.path.isdir(report_path):
        raise ExtractError(f"{unreadable} is not a file", code=LVS_REPORT_UNREADABLE)
    try:
        with open(report_path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ExtractError(
            f"{unreadable} could not be read as JSON: {exc}",
            code=LVS_REPORT_UNREADABLE,
        ) from exc
    if not isinstance(document, dict):
        raise ExtractError(
            f"{unreadable} must be a JSON object (a 'klt lvs --format json' "
            f"report), not {type(document).__name__}",
            code=LVS_REPORT_UNREADABLE,
        )
    status = document.get("status")
    if not isinstance(status, str):
        raise ExtractError(
            f"{unreadable} has no 'status' field -- not a 'klt lvs' JSON report",
            code=LVS_REPORT_UNREADABLE,
        )
    rows = document.get("net_correspondence")
    if not isinstance(rows, list):
        raise ExtractError(
            f"{unreadable} has no 'net_correspondence' array -- not a 'klt "
            "lvs' JSON report",
            code=LVS_REPORT_UNREADABLE,
        )
    if document.get("engine") == _LVS_ENGINE_WITHOUT_CORRESPONDENCE:
        raise ExtractError(
            f"{unreadable} was produced by the "
            f"'{_LVS_ENGINE_WITHOUT_CORRESPONDENCE}' engine, which records no "
            "net correspondence (docs/cli/lvs.md) -- rerun klt lvs with "
            "--engine klayout",
            code=LVS_REPORT_UNREADABLE,
        )
    if status != LVS_MATCH_STATUS:
        raise ExtractError(
            f"{unreadable} has status {status!r}, not {LVS_MATCH_STATUS!r} -- "
            "reference net names are only valid for a layout LVS has verified",
            code=LVS_REPORT_NOT_MATCHED,
        )
    return LvsNetNames(
        rows=tuple(_checked_rows(rows, unreadable)),
        report_sha256=sha256_file(report_path),
    )


def _checked_rows(rows: list[Any], unreadable: str) -> list[dict[str, Any]]:
    """``net_correspondence`` as typed objects, refusing any element that is
    not an object carrying both a ``layout`` and a ``reference`` key."""
    checked: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if not (isinstance(row, dict) and "layout" in row and "reference" in row):
            shape = (
                f"an object with keys {sorted(row)}"
                if isinstance(row, dict)
                else type(row).__name__
            )
            raise ExtractError(
                f"{unreadable}: net_correspondence[{index}] is not an object "
                f"with 'layout' and 'reference' keys (got {shape})",
                code=LVS_REPORT_UNREADABLE,
            )
        checked.append(row)
    return checked


def apply_lvs_net_names(
    netlist: kdb.Netlist,
    top_name: str,
    source: LvsNetNames | None,
    out: dict[str, Any] | None,
) -> None:
    """Rename every top-circuit net ``source.rows`` covers to its reference
    name, recording the summary block in ``out``.

    A no-op (``out`` untouched) when ``source`` is ``None``, so the call
    site in :func:`~klayout_tools.extract._extract_netlist` needs no branch.
    Called after every other net-rename pass, because ``klt lvs`` read its
    layout names off the end of the very same passes: the names looked up
    here are the ones the report spells. Everything downstream -- the
    ``devices[]``/``nets[]`` report, the parasitics passes, the SPEF writer
    and the written netlist -- then sees one spelling.

    **Which nets are renamed.** Only nets of the top circuit, and only those
    whose ``layout`` name is borne by exactly one of its nets -- or, when
    several bear it, the one whose attachment list is the row's
    ``layout_structural_id`` (issue #9342; see :func:`_same_named_net`).
    ``klt extract`` is flat, so the top circuit is where the design's nets are;
    the pin-only stub circuits ``--abstract-cells`` leaves behind keep their
    own (physical) pin names, and a row naming only such a net is counted
    under ``unapplied.other_circuit``. A row with no reference name (a
    layout-only supply pin of a ``gate-level-verilog`` reference), or one the
    comparer flagged ``heuristic`` -- a guessed supply pairing, not a
    verified one -- is likewise left alone and counted: there is no verified
    name to apply.

    **Refused, never guessed.** A ``layout`` name that matches no net of any
    circuit (:data:`LVS_NET_UNKNOWN`), one borne by several top-circuit nets
    that the row's identity does not single out, or one *net* paired with two
    different reference names (:data:`LVS_NET_AMBIGUOUS`), and a rename that
    would put two nets under one name -- one reference name for two layout
    nets, a reference name a net that keeps its name already has, or one
    carrying ngspice's hierarchy separator (issue #2145)
    (:data:`LVS_NET_CONFLICT`) -- all raise before any net is touched. Names
    are resolved before any is written, so a swap-shaped correspondence
    (``OUT -> Y`` beside ``$2 -> OUT``) applies cleanly rather than colliding
    with a name that is about to move.

    ``out`` receives ``{"renamed_count", "renamed_sample", "unapplied",
    "report_sha256"}``: the count, up to :data:`LVS_NET_NAMES_SAMPLE`
    ``{"from", "to"}`` entries sorted by ``from`` then ``to``, the per-reason
    tally of rows that named no top-circuit net, and the report's digest.
    """
    if source is None:
        return
    top_bearers, other_circuit_names = _index_net_names(netlist, top_name)
    unapplied = {"no_reference": 0, "heuristic": 0, "other_circuit": 0}
    targets = _resolve_targets(
        top_bearers, other_circuit_names, source.rows, top_name, unapplied
    )
    renames = _checked_renames(top_bearers, targets, top_name)
    renamed: list[dict[str, str]] = []
    renamed_names: set[str] = set()
    for net, (layout, reference) in sorted(renames.items(), key=lambda item: item[1]):
        net.name = reference
        renamed.append({"from": layout, "to": reference})
        renamed_names.add(reference)
    _rename_pins(netlist.circuit_by_name(top_name), renamed_names)
    if out is not None:
        out.update(
            {
                "renamed_count": len(renamed),
                "renamed_sample": renamed[:LVS_NET_NAMES_SAMPLE],
                "unapplied": unapplied,
                "report_sha256": source.report_sha256,
            }
        )


def lvs_net_names_warnings(out: Mapping[str, Any] | None) -> list[str]:
    """Zero or one ``warnings[]`` entry for a finished
    :func:`apply_lvs_net_names` pass, read off the block it left in ``out``
    (issue #9371).

    The pass fails closed on every report that is *wrong* -- an unknown,
    ambiguous or conflicting row raises before any net is touched -- but a
    valid match whose correspondence simply renames nothing (an empty
    ``net_correspondence``, rows that were all guessed or had no reference
    name, or names the layout already bears) is a successful run, and
    ``renamed_count: 0`` in the response was its only trace. A flow that
    opted in precisely to stop depending on ``$N`` spellings then proceeded
    on ``$N`` names with nothing to show for it, so the call site says so in
    ``warnings``, naming the ``unapplied`` tallies -- the never-a-silent-no-op
    shape ``--def-net-names`` already has.

    Returns a list -- empty unless ``out`` is a block whose ``renamed_count``
    is ``0``: a positive count warns nothing even with unapplied rows, and an
    empty or ``None`` block (the flag was not given, or no block was
    requested) is silent, so the unflagged output stays byte-identical -- so
    the call site in :func:`~klayout_tools.extract._extract_netlist` stays a
    single unconditional ``warnings.extend(...)``.
    """
    if out is None or out.get("renamed_count") != 0:
        return []
    unapplied = out["unapplied"]
    return [
        "--net-names-from-lvs: no net was renamed -- the matched LVS report's "
        "net_correspondence renames nothing in this extraction (unapplied rows: "
        f"no_reference {unapplied['no_reference']}, "
        f"heuristic {unapplied['heuristic']}, "
        f"other_circuit {unapplied['other_circuit']}; every other row's "
        "reference name already equals its layout name) -- net names are unchanged"
    ]


def _index_net_names(
    netlist: kdb.Netlist, top_name: str
) -> tuple[dict[str, list[kdb.Net]], set[str]]:
    """``({report spelling: the top circuit's nets so named}, {every report
    spelling borne by a net of any other circuit})`` -- the index the rows
    are resolved against, in the same ``spice_safe_net_name`` spelling ``klt
    lvs`` writes them in. ``kdb`` returns a fresh ``Net`` wrapper per
    enumeration, so this is the pass's **only** walk of the circuit's nets:
    every net it renames, and every key its targets are keyed on, is one of
    the wrappers stored here.
    """
    top_bearers: dict[str, list[kdb.Net]] = {}
    other_circuit_names: set[str] = set()
    for circuit in netlist.each_circuit():
        for net in circuit.each_net():
            name = spice_safe_net_name(net.expanded_name())
            if circuit.name == top_name:
                top_bearers.setdefault(name, []).append(net)
            else:
                other_circuit_names.add(name)
    return top_bearers, other_circuit_names


def _rename_pins(circuit: kdb.Circuit | None, renamed_names: set[str]) -> None:
    """Give every pin whose net was just renamed the net's new name.

    Pin names are cosmetic under ``use_net_names`` (the writer emits the
    *net* name in the ``.SUBCKT`` header), but ``make_top_level_pins()``
    named each pin after its net, so a pin left behind would print a stale
    ``* pin`` comment above a renamed ``.SUBCKT`` line -- the same trailing
    pass ``extract._rewrite_dotted_net_names`` makes.
    """
    if circuit is None:
        return
    for pin in circuit.each_pin():
        pin_net = circuit.net_for_pin(pin.id())
        if pin_net is None:
            continue
        name = spice_safe_net_name(pin_net.expanded_name())
        if name in renamed_names:
            circuit.rename_pin(pin.id(), name)


def _resolve_targets(
    top_bearers: Mapping[str, Sequence[kdb.Net]],
    other_circuit_names: set[str],
    rows: Sequence[Mapping[str, Any]],
    top_name: str,
    unapplied: dict[str, int],
) -> dict[kdb.Net, str]:
    """``{net: reference name}`` for every top-circuit net the rows cover (a
    row whose two names are equal included -- it renames nothing, but still
    pins its net to that name for the conflict check). A row finds its net by
    its ``layout`` name while one net bears it, and by the row's
    ``layout_structural_id`` once several do (issue #9342)."""
    targets: dict[kdb.Net, str] = {}
    for row in rows:
        layout, reference = row["layout"], row["reference"]
        if layout is None or reference is None:
            unapplied["no_reference"] += 1
            continue
        if row.get("heuristic") is True:
            unapplied["heuristic"] += 1
            continue
        bearers = top_bearers.get(layout)
        if not bearers:
            if layout in other_circuit_names:
                unapplied["other_circuit"] += 1
                continue
            raise ExtractError(
                f"--net-names-from-lvs: net_correspondence names layout net "
                f"{layout!r}, which this extraction does not have -- the LVS "
                "report describes a different layout, or was produced with "
                "different net-naming options (--def-net-names, --pins, "
                "--label-layer); no net was renamed",
                code=LVS_NET_UNKNOWN,
            )
        net = (
            bearers[0] if len(bearers) == 1 else _same_named_net(bearers, row, top_name)
        )
        previous = targets.setdefault(net, reference)
        if previous != reference:
            raise ExtractError(
                f"--net-names-from-lvs: net_correspondence pairs layout net "
                f"{layout!r} with both {previous!r} and {reference!r} in "
                f"{top_name!r}; no net was renamed",
                code=LVS_NET_AMBIGUOUS,
            )
    return targets


def _same_named_net(
    bearers: Sequence[kdb.Net], row: Mapping[str, Any], top_name: str
) -> kdb.Net:
    """The one net among the same-named ``bearers`` that ``row`` names: the
    one whose attachment list (:func:`net_attachment_id`) is the row's
    ``layout_structural_id``. Refused (:data:`LVS_NET_AMBIGUOUS`) when that
    identity is missing -- a report older than issue #9342 -- matches none
    of them, or is shared by all of them: nothing then tells them apart."""
    identity = row.get("layout_structural_id")
    if identity is None:
        why = (
            "the row carries no structural identity to tell them apart -- rerun "
            "klt lvs for a report that carries layout_structural_id, give those "
            "nets distinct labels, or rerun both commands with --def-net-names"
        )
    else:
        matches = [net for net in bearers if net_attachment_id(net) == identity]
        if len(matches) == 1:
            return matches[0]
        why = (
            f"{len(matches)} of them share structural identity {identity!r} -- "
            "the nets are wired alike; give them distinct labels, or rerun both "
            "commands with --def-net-names"
            if matches
            else f"none of them has structural identity {identity!r} -- the LVS "
            "report describes a different layout or was produced with different "
            "net-naming options"
        )
    raise ExtractError(
        f"--net-names-from-lvs: {len(bearers)} nets of {top_name!r} are named "
        f"{row['layout']!r}, so net_correspondence cannot say which one is "
        f"reference net {row['reference']!r} ({why}); no net was renamed",
        code=LVS_NET_AMBIGUOUS,
    )


def _checked_renames(
    top_bearers: Mapping[str, Sequence[kdb.Net]],
    targets: Mapping[kdb.Net, str],
    top_name: str,
) -> dict[kdb.Net, tuple[str, str]]:
    """``{net: (layout name, reference name)}`` for ``targets`` minus the
    renames that change nothing, after refusing every rename that would
    leave two nets of the top circuit sharing a name."""
    renames: dict[kdb.Net, tuple[str, str]] = {}
    for net, reference in targets.items():
        layout = spice_safe_net_name(net.expanded_name())
        if layout != reference:
            renames[net] = (layout, reference)
    # A name being vacated is free for another net to take, so only the
    # names of nets that are *not* renamed stay occupied.
    occupied = {
        spice_safe_net_name(net.expanded_name())
        for bearers in top_bearers.values()
        for net in bearers
        if net not in renames
    }
    claimed: dict[str, kdb.Net] = {}
    for net, (layout, reference) in sorted(renames.items(), key=lambda item: item[1]):
        if SPICE_HIERARCHY_SEPARATOR in reference:
            raise ExtractError(
                f"--net-names-from-lvs: reference net {reference!r} contains "
                f"'{SPICE_HIERARCHY_SEPARATOR}', ngspice's hierarchy separator "
                "(issue #2145) -- rename it in the reference netlist; no net "
                "was renamed",
                code=LVS_NET_CONFLICT,
            )
        first = claimed.setdefault(reference, net)
        if first is not net:
            # Same display name on both sides of the arrow: add the identity.
            twins = (
                f" ({net_attachment_id(first)!r} and {net_attachment_id(net)!r})"
                if renames[first][0] == layout
                else ""
            )
            raise ExtractError(
                f"--net-names-from-lvs: reference net {reference!r} is paired "
                f"with two layout nets of {top_name!r}, {renames[first][0]!r} and "
                f"{layout!r}{twins} -- two nets cannot take one name; no net "
                "was renamed",
                code=LVS_NET_CONFLICT,
            )
        if reference in occupied:
            raise ExtractError(
                f"--net-names-from-lvs: reference net {reference!r} for layout "
                f"net {layout!r} is already the name of another net of "
                f"{top_name!r} that the correspondence does not cover -- "
                f"renaming would leave two nets named {reference!r}; no net "
                "was renamed",
                code=LVS_NET_CONFLICT,
            )
    return renames


def _dotted_rename_display(name: str) -> str:
    """:func:`spice_safe_net_name`'s reporting spelling with its ``.`` ->
    ``_`` rewrite (issue #2145) deliberately *left out* -- the only correct
    way to show the "before" side of a :func:`_rewrite_dotted_net_names`
    rename in a ``warnings[]`` message.

    Passing the pre-rename name through ``spice_safe_net_name`` itself would
    apply the very rewrite the message is reporting, printing a useless
    ``X_y -> X_y``; printing the raw ``Net.expanded_name()`` instead would
    show a comma-joined (``X.y,Z``) or bare-``$`` spelling that appears in no
    other artifact. This keeps the other two rewrites so both sides of the
    arrow read in the same namespace as ``nets[].name``.
    """
    shown = name.replace(",", "|")
    return "\\" + shown if shown.startswith("$") else shown


#: How many `before -> after` examples a `_dotted_rename_warnings` entry
#: spells out before collapsing the rest into a `+<n> more` tail -- the same
#: "show a handful, count the rest" shape `--def-net-names`' own unresolved
#: -name warning already uses.
_DOTTED_RENAME_WARNING_EXAMPLES = 5


def _dotted_rename_warnings(renames: list[tuple[str, str, str]]) -> list[str]:
    """Zero or one ``warnings[]`` entry disclosing what
    :func:`_rewrite_dotted_net_names` renamed (issue #2145).

    Returns a list (empty when nothing was renamed, which is the usual case)
    so the call site in :func:`_extract_netlist` stays a single unconditional
    ``warnings.extend(...)`` rather than another branch in an already very
    long function.

    The rename is deliberately loud rather than silent: a caller holding a
    net name from *outside* this run -- a DEF, a schematic, a previous
    report, a hand-written ``--critical-net`` argument -- needs to know its
    dotted spelling no longer appears in any artifact.
    """
    if not renames:
        return []
    shown = renames[:_DOTTED_RENAME_WARNING_EXAMPLES]
    examples = ", ".join(
        f"{_dotted_rename_display(before)} -> {spice_safe_net_name(after)}"
        for _circuit, before, after in shown
    )
    more = len(renames) - len(shown)
    count_phrase = (
        "1 net carried a hierarchical name"
        if len(renames) == 1
        else f"{len(renames)} nets carried hierarchical names"
    )
    verb = "was" if len(renames) == 1 else "were"
    return [
        f"{count_phrase} containing '.' (ngspice's own hierarchy separator, "
        f"which makes the node unaddressable by its written name) and "
        f"{verb} renamed with '_' instead ({examples}"
        + (f", +{more} more" if more > 0 else "")
        + ") -- nets[], the written netlist, the SPEF and any `klt lvs` "
        "output all use the renamed spelling, and so must "
        "--critical-net/--distributed-rc/--mom-net/--mom-rlc-net"
    ]

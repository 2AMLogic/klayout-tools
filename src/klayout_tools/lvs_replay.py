"""``klt lvs --check --rerun`` replay helpers, split out of ``lvs.py``
per the per-file size ratchet (issue #5610's compaction knob included).

Each helper turns a committed report's own echo back into the request
fields that reproduce it, so a rerun does not report the echo as drift.
Reference conversion replay lives in :mod:`klayout_tools.lvs_reference_replay`.
:func:`_run_reconstructed_lvs` is the run a reconstructed request goes to.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ._provenance import INPUT_ROLE_LAYOUT
from ._report_verify import get_path, strip_path_patterns
from .extract_label_scope import strip_dangling_label_override_warnings
from .lvs_anonymous_handles import _ANONYMOUS_HANDLE, canonicalize_device_handles
from .lvs_base import LvsError
from .lvs_reference_replay import (
    _reference_conversion_replay as _reference_conversion_replay,
)
from .lvs_reference_replay import (
    rerun_with_conversion_paths as rerun_with_conversion_paths,
)

if TYPE_CHECKING:
    from .decks.user_deck import DeckPin


def _validate_omit_mismatches(value: Any) -> bool:
    """Optional top-level ``request.omit_mismatches`` (issue #5610, the
    request-document counterpart of ``klt lvs --omit-mismatches``): blank
    the response's ``mismatches[]`` to ``[]`` beside a ``mismatches_omitted:
    true`` echo, keeping every summary field (the tally runs over the full
    list before the blanking, see
    :func:`klayout_tools.lvs_report.assemble_lvs_report`). Omitted/``None``
    is ``False``: the response is unchanged apart from the always-present
    ``mismatches_omitted`` echo. A non-boolean value is a clean
    :class:`LvsError`, the same discipline ``request.portable_paths``
    applies -- never a silent no-op."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise LvsError("request.omit_mismatches must be a boolean")
    return value


def _validate_omit_net_correspondence(value: Any) -> bool:
    """Optional top-level ``request.omit_net_correspondence`` (issue #11147,
    the request-document counterpart of ``klt lvs
    --omit-net-correspondence``): blank the response's
    ``net_correspondence[]`` to ``[]`` beside a
    ``net_correspondence_omitted: true`` echo and a
    ``net_correspondence_count`` of the rows dropped, keeping ``status``,
    ``counts`` and the FinFET ``power_connectivity`` derivation, which are
    all computed from the full list before the blanking (see
    :func:`klayout_tools.lvs_report.assemble_lvs_report`). Callers read an
    absent key as ``False``; any supplied non-boolean, ``null`` included, is
    a clean :class:`LvsError`."""
    if not isinstance(value, bool):
        raise LvsError("request.omit_net_correspondence must be a boolean")
    return value


def _combine_devices_max_attempts_replay_options(
    echoed: dict[str, Any],
) -> dict[str, Any]:
    """``{"combine_devices_max_attempts": <echoed value>}`` when the committed
    report recorded one (issue #2682), else ``{}`` so a legacy report replays
    at the parser's default. The value is passed through unmodified, so a
    malformed recorded budget is rejected by the parser on replay rather than
    silently becoming a valid one."""
    key = "combine_devices_max_attempts"
    return {key: echoed[key]} if key in echoed else {}


def _strict_top_level_pin_count_replay_options(
    echoed: Mapping[str, Any],
) -> dict[str, Any]:
    """Issue #2845: re-assert ``strict_top_level_pin_count`` only when it was
    on (``false`` is the default). A helper keeps
    :func:`_reconstruct_lvs_request` within its complexity baseline."""
    # Issues #2845/#3650/#5125: each is re-asserted only when it was on.
    keys = ("strict_top_level_pin_count", "compare_mos_flavour", "ignore_mos_bulk")
    return {key: True for key in keys if echoed.get(key) is True}


def _reference_conversion_echo(
    reference_form: str,
    reference_spec: dict[str, Any],
    pin_order_files: list[str] | None = None,
    source_cards: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Record the conversion settings needed to replay the original reference.

    Subcircuit calls need the deck and device map. Gate-level Verilog needs
    the library, PDK settings and resolved pin-order files. Plain-element
    SPICE carries this echo when replay needs a deck (it selects how the
    reader classes devices), a source-card policy, a device bulk map or
    SG13G2 ideal-passive bindings.
    """
    echo: dict[str, Any]
    device_bulk = reference_spec.get("device_bulk")
    deck = reference_spec.get("deck")
    if reference_form == "subckt-call":
        echo = {
            "form": reference_form,
            "deck": reference_spec.get("deck"),
            "device_map": reference_spec.get("device_map"),
        }
    elif reference_form == "gate-level-verilog":
        echo = {
            "form": reference_form,
            "library": reference_spec.get("library"),
            "pdk": reference_spec.get("pdk"),
            "pdk_root": reference_spec.get("pdk_root"),
            "pin_order_files": list(pin_order_files) if pin_order_files else None,
        }
    elif deck or source_cards or device_bulk or reference_spec.get("ideal_passives"):
        echo = {"form": reference_form, **({"deck": deck} if deck else {})}
    else:
        return {}
    if source_cards:
        echo["source_cards"] = dict(source_cards)
    if reference_spec.get("ideal_passives"):
        echo["ideal_passives"] = reference_spec["ideal_passives"]
    if device_bulk:
        echo["device_bulk"] = dict(device_bulk)
    return {"reference_conversion": echo}


def _hints_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """``{"hints": {...}}`` rebuilding every echoed ``request.hints`` entry
    from the committed report -- ``constant_nets`` from
    ``constant_nets_applied`` (issue #3014) and ``same_nets`` from
    ``same_nets_applied`` (issue #8670) -- as one ``hints`` dict, so neither
    replay overwrites the other; ``{}`` when the report echoed neither.

    A recorded pair list is passed through as given (shallow-copied), so a
    malformed committed entry is rejected by the hint parser on replay rather
    than silently becoming a valid one. The other ``request.hints`` entries
    (``equivalent_pins``, ``layout_short_nets``) are not echoed and stay
    best-effort. Issue #9731: the ``klayout-runset`` engine echoes the
    request's ``hints`` verbatim (its ``short_nets.nets`` groups) as a
    top-level ``hints`` field, which is replayed here as given. The
    ``options.derive_net_anchors`` pairs
    (issue #9146) are not declarations and are not replayed here: they live
    in ``derived_net_anchors``, name nets of one extraction, and are derived
    again by the opt-in that :func:`_derive_net_anchors_replay_options`
    re-asserts.
    """
    hints: dict[str, Any] = {}
    echoed = committed.get("hints")
    if isinstance(echoed, dict) and echoed:
        hints.update(echoed)
    applied = committed.get("constant_nets_applied")
    if isinstance(applied, dict) and applied:
        hints["constant_nets"] = dict(applied)
    pairs = committed.get("same_nets_applied")
    if isinstance(pairs, list) and pairs:
        hints["same_nets"] = list(pairs)
    return {"hints": hints} if hints else {}


def _same_nets_echo(pairs, declared=None) -> dict[str, Any]:
    """``{"same_nets_applied": [[layout_net, reference_net], ...]}`` for the
    ``hints.same_nets`` pairs a run declared (issue #8670), else ``{}``.

    Records what was *declared*, in declaration order, whether the comparer
    confirmed each pair or refused it, so ``--rerun`` can rebuild the compare.
    ``declared`` is the request's entries, one per pair: a position selector
    (issue #11197) is recorded as written, since the net name alone would
    rebind the first net of that name. Absent for no pairs, keeping every
    other report byte-identical.
    """
    if not pairs:
        return {}
    applied = [[layout_net, reference_net] for layout_net, reference_net in pairs]
    for echo, entry in zip(applied, declared or (), strict=bool(declared)):
        if isinstance(entry[0], dict):
            echo[0] = entry[0]
    return {"same_nets_applied": applied}


def _omit_mismatches_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """``{"omit_mismatches": True}`` when the committed report echoed the
    ``--omit-mismatches`` compaction, else ``{}`` (issue #5610).

    The replay is what keeps ``--check --rerun`` off the false-drift shape
    issue #1205 already produced once: a compacted committed report
    (``mismatches: []``) diffed against a fresh, uncompacted list reports
    every entry as drift. It follows the ``erc.py`` shape -- read the
    committed report's own ``mismatches_omitted`` response echo and re-assert
    it as a top-level *request* field -- rather than the
    ``_strict_top_level_pin_count_replay_options`` helpers, because this is
    a response echo, not an entry of the ``options`` block (which only
    echoes compare-shaping inputs). Used by both
    :func:`_reconstruct_lvs_request` and
    :func:`_reconstruct_runset_request`, so a runset report replays the
    omission too instead of rerunning uncompacted."""
    return {"omit_mismatches": True} if committed.get("mismatches_omitted") else {}


def _omit_net_correspondence_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """``{"omit_net_correspondence": True}`` when the committed report
    echoed the ``--omit-net-correspondence`` compaction, else ``{}``
    (issue #11147) -- the ``net_correspondence`` counterpart of
    :func:`_omit_mismatches_replay`, read off the report's own
    ``net_correspondence_omitted`` echo by both
    :func:`~klayout_tools.lvs._reconstruct_lvs_request` and
    :func:`~klayout_tools.lvs._reconstruct_runset_request`. ``true`` only:
    a report predating the field carries no echo and replays uncompacted,
    exactly as it was produced. Validate supplied metadata before replay:
    Python's scalar equality makes numbers and booleans compare equal."""
    omitted = committed.get("net_correspondence_omitted", False)
    if not isinstance(omitted, bool):
        raise LvsError("committed report net_correspondence_omitted must be a boolean")
    count = committed.get("net_correspondence_count", 0)
    if type(count) is not int or count < 0:
        raise LvsError(
            "committed report net_correspondence_count must be a nonnegative integer"
        )
    return {"omit_net_correspondence": True} if omitted else {}


def _net_correspondence_rerun_excludes(
    committed: Mapping[str, Any],
) -> set[tuple[str, ...]]:
    """Only a report predating both fields can omit them from the drift diff."""
    fields = {"net_correspondence_omitted", "net_correspondence_count"}
    if committed.keys() & fields:
        return set()
    return {(field,) for field in fields}


def _run_reconstructed_lvs(
    request: dict[str, Any], *, deck_pin: DeckPin | None = None
) -> dict[str, Any]:
    """:func:`run_lvs` on a :func:`~klayout_tools.lvs._reconstruct_lvs_request`
    result, adding ``--rerun`` context to a reference-netlist parse failure
    (issue #2250).

    A report without a ``reference_conversion`` echo (committed before issues
    #2673/#4353) reconstructs without ``reference.form``, so the reference is
    re-read as the default ``"plain-element"`` SPICE. When the original
    request used a non-default form (e.g. a
    ``"gate-level-verilog"`` ``.v`` reference), that read fails with the
    generic "could not parse reference netlist" error, which on its own does
    not point at the cause. The original form is unknowable from the report
    -- the reference's extension is only a hint -- so the added context says
    it *may* have been non-default, and names cheap ``--check`` (without
    ``--rerun``) as the workaround. The underlying message is kept verbatim
    and chained via ``raise ... from``. Every other failure (layout, deck,
    engine, or any other reference error) propagates unchanged. Lives here
    rather than in ``lvs`` so that module stays under its size ratchet
    (issue #11147); ``run_lvs`` itself is imported deferred, below.
    """
    # Deferred: `run_lvs` and the parse-error class live in ``lvs``, which
    # imports this module.
    from .lvs import _ReferenceNetlistParseError, run_lvs

    try:
        return run_lvs(json.dumps(request), supervise=True, _deck_pin=deck_pin)
    except _ReferenceNetlistParseError as exc:
        raise LvsError(
            f"{exc}. Note: --rerun reconstructs the request from the committed "
            "report, which never records reference.form, so the reference "
            'netlist was re-read as the default "plain-element" SPICE form; the '
            "original request may have used a non-default reference.form "
            '(e.g. "gate-level-verilog" or "subckt-call"). If so, verify this '
            "report with cheap mode instead: klt lvs --check <report> (without "
            '--rerun) -- see docs/cli/lvs.md, "Full mode (--rerun)".'
        ) from exc


def _compare_timeout_replay_options(echoed: Mapping[str, Any]) -> dict[str, Any]:
    """`{"compare_timeout_s": n}` when set, else `{}` (issue #4165): used both
    to echo the option and to replay it, so an unset option leaves the report
    and the reconstructed request byte-identical to before."""
    value = echoed.get("compare_timeout_s")
    return {} if value is None else {"compare_timeout_s": value}


def _anchor_top_level_pins_replay_options(echoed: dict[str, Any]) -> dict[str, Any]:
    """``{"anchor_top_level_pins": <bool>}`` when the committed report echoed
    an explicit value for it, else ``{}`` (issue #2692).

    Includes ``false``: unlike every other option
    :func:`_reconstruct_lvs_request` replays, omitting this one does **not**
    mean "off" for every reference form -- a ``gate-level-verilog`` request
    that omits it gets anchoring *on* (see
    :func:`_anchor_top_level_pins_enabled`). Dropping an explicit ``false``
    would therefore replay the original compare with anchoring turned on, and
    report the resulting (correct, but different) verdict as drift.
    """
    requested = echoed.get("anchor_top_level_pins")
    return {"anchor_top_level_pins": requested} if isinstance(requested, bool) else {}


def _derive_net_anchors_replay_options(echoed: Mapping[str, Any]) -> dict[str, Any]:
    """``{"derive_net_anchors": True}`` when the committed report echoed the
    opt-in, else ``{}`` (issue #9146).

    Only the opt-in is replayed, never the pairs: the ``derived_net_anchors``
    block names nets of the extraction that produced them (an unnamed layout
    net by its ``$<cluster id>`` expanded name), so the rerun derives its own
    from the circuits it compares. ``strict_reference_parameters`` (issue
    #10538), the other opt-in echoed only when on, is replayed the same way.
    """
    keys = ("derive_net_anchors", "strict_reference_parameters")
    return {key: True for key in keys if echoed.get(key) is True}


def _supply_nets_replay_options(echoed: dict[str, Any]) -> dict[str, Any]:
    names = echoed.get("supply_nets")
    return {"supply_nets": list(names)} if isinstance(names, list) else {}


def _layout_conversion_echo(layout_spec: Mapping[str, Any]) -> dict[str, Any]:
    """``{"layout_conversion": {...}}`` for ``layout.form: "subckt-call"``
    (issue #8306), else ``{}`` -- the layout twin of
    :func:`_reference_conversion_echo`, so ``--check --rerun`` can replay the
    conversion. Absent otherwise, keeping every other report byte-identical."""
    if layout_spec.get("form") != "subckt-call":
        return {}
    return {
        "layout_conversion": {
            "form": "subckt-call",
            "deck": layout_spec.get("deck"),
            "device_map": layout_spec.get("device_map"),
            "deck_options": layout_spec.get("deck_options"),
        }
    }


def _layout_conversion_replay(
    committed: dict[str, Any], layout_spec: dict[str, Any], layout: Any
) -> dict[str, Any]:
    """``layout_spec`` extended to replay a committed report's
    ``layout_conversion`` echo (issue #8306): the recorded layout is then the
    pre-extracted netlist, not a GDS. Unchanged for a report without one."""
    echoed = committed.get("layout_conversion")
    if not isinstance(echoed, dict) or echoed.get("form") != "subckt-call":
        return layout_spec
    spec = {k: v for k, v in layout_spec.items() if k != "file"}
    spec.update({"netlist": layout, "form": "subckt-call"})
    if echoed.get("deck") is not None:
        spec["deck"] = echoed["deck"]
    for key in ("device_map", "deck_options"):
        if isinstance(echoed.get(key), dict):
            spec[key] = dict(echoed[key])
    return spec


#: The parameter disclosures whose ``device.layout`` may carry KLayout's
#: anonymous per-run device counter (issue #8736). Every other mismatch
#: category keeps its existing comparison rule.
_ANONYMOUS_HANDLE_CATEGORIES = (
    "device.parameter_tolerated",
    "device.parameter_excluded",
    "device.parameter_tile_matched",
)
#: ``--backend batch``'s transport record (issue #10076): where the compare
#: ran, never what it compared, and a local replay cannot produce it.
_TRANSPORT_PATHS = frozenset({("environment", "remote")})


def _canonicalize_lvs_report_for_rerun_diff(report: dict[str, Any]) -> dict[str, Any]:
    """The ``--rerun`` / ``klt evidence canonicalize --kind lvs`` view of an LVS
    report (issue #8736): for an extracted layout, ``device.layout`` of every
    disclosure in :data:`_ANONYMOUS_HANDLE_CATEGORIES` that holds an anonymous
    handle (``\\$70``) reads as
    a JSON object distinct from every named string. KLayout allocates handles
    per run, so an unchanged replay could renumber them and report ``drifted``.

    The same handles in ``layout_structural_id`` of ``net_correspondence[]``
    and ``mismatches[].net`` take canonical names instead (issue #10819,
    :func:`~klayout_tools.lvs_anonymous_handles.canonicalize_device_handles`).

    Within each affected category, order disclosures by reference device
    and remaining content. The raw report keeps the writer's handle-based order
    and its diagnostic names. ``environment.remote`` (issue #10076, ``--backend
    batch``) is dropped: where the compare ran is not what it compared, and a
    local replay never produces it. Reapplying the view gives the same result.

    The issue #11715 ``warnings[]`` entry for a ``label_layers`` override
    whose conductor the layout never draws is dropped too: it postdates
    every report that carries such an override, and whether it fires is
    fixed by the layout digest, the ``label_layers`` echo and the deck,
    which the diff still compares.
    """
    report = strip_dangling_label_override_warnings(
        strip_path_patterns(report, _TRANSPORT_PATHS)
    )
    # A SPICE instance such as R$17 has the same reported name as an extraction counter.
    if get_path(report, ("provenance", "input", "role")) != INPUT_ROLE_LAYOUT:
        return report
    mismatches = report.get("mismatches")
    if not isinstance(mismatches, list):
        return report
    normalized = mismatches.copy()
    for category in _ANONYMOUS_HANDLE_CATEGORIES:
        positions = []
        has_anonymous = False
        for index, entry in enumerate(mismatches):
            if not isinstance(entry, dict) or entry.get("category") != category:
                continue
            device = entry.get("device")
            if not isinstance(device, dict):
                continue
            positions.append(index)
            layout = device.get("layout")
            if isinstance(layout, str) and _ANONYMOUS_HANDLE.fullmatch(layout):
                normalized[index] = {
                    **entry,
                    "device": {**device, "layout": {"anonymous": True}},
                }
                has_anonymous = True
        if has_anonymous:
            # Match by reference first so an explicit layout rename stays on its
            # own row. The full disclosure breaks ties across parameters and values.
            ordered = sorted(
                (normalized[i] for i in positions),
                key=lambda row: json.dumps(
                    [row["device"].get("reference"), row], sort_keys=True
                ),
            )
            for index, entry in zip(positions, ordered, strict=True):
                normalized[index] = entry
    return canonicalize_device_handles({**report, "mismatches": normalized})


#: The ``details`` keys of the fold-lineage evidence issue #9208 attaches to a
#: ``device.unmatched`` / ``device.property`` finding that involves an
#: ``options.combine_devices`` fold.
_COMBINE_LINEAGE_DETAILS = ("constituents", "combined_parameters")


def _details_of(entry: Any) -> dict[str, Any] | None:
    details = entry.get("details") if isinstance(entry, dict) else None
    return details if isinstance(details, dict) else None


def _carries_combine_lineage(mismatches: list[Any]) -> bool:
    return any(
        any(key in details for key in _COMBINE_LINEAGE_DETAILS)
        for details in (_details_of(entry) for entry in mismatches)
        if details is not None
    )


def _combine_lineage_rerun_excludes(
    committed: dict[str, Any], fresh: dict[str, Any]
) -> set[tuple[str, ...]]:
    """The ``mismatches[i].details`` paths a rerun diff skips because the
    committed report predates the fold-lineage evidence (issue #9208).

    A report predates it when none of its mismatches carries a key of
    :data:`_COMBINE_LINEAGE_DETAILS`. The fresh report then carries them on
    the fold findings the committed one recorded bare, and comparing the two
    would report the current build's richer ``details`` as drift on fields the
    committed report never had -- the rule ``rerun_lvs_report`` already
    applies to the request-echo fields it gained over time. A fresh entry
    whose ``details`` holds nothing else is skipped whole, because the
    committed entry's ``details`` there is ``null`` and the diff would
    otherwise stop at that parent. The paths are concrete, one per fresh
    entry, because the shared diff rejects list wildcards; a length mismatch
    between the two lists drifts as a whole anyway and excludes nothing. A
    committed report that carries the evidence on any entry excludes nothing,
    so a changed constituent or combined parameter is compared like any
    other field.
    """
    committed_mismatches = committed.get("mismatches")
    fresh_mismatches = fresh.get("mismatches")
    if not (
        isinstance(committed_mismatches, list)
        and isinstance(fresh_mismatches, list)
        and len(committed_mismatches) == len(fresh_mismatches)
    ):
        return set()
    if _carries_combine_lineage(committed_mismatches):
        return set()
    lineage_keys = set(_COMBINE_LINEAGE_DETAILS)
    exclude: set[tuple[str, ...]] = set()
    for index, (committed_entry, fresh_entry) in enumerate(
        zip(committed_mismatches, fresh_mismatches, strict=True)
    ):
        details = _details_of(fresh_entry) or {}
        keys = lineage_keys & set(details)
        if not keys:
            continue
        if set(details) <= keys and _details_of(committed_entry) is None:
            exclude.add(("mismatches", str(index), "details"))
        else:
            exclude.update(("mismatches", str(index), "details", key) for key in keys)
    return exclude

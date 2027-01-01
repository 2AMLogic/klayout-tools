"""Canonical comparison and connectivity hashes for serialized extract reports."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .extract_canonical_alias import as_written, canonical_alias
from .extract_label_scope import strip_dangling_label_override_warnings
from .extract_unread_labels import restore_original_label_warnings

# `\$<n>` -- the escaped spelling `spice_safe_net_name` gives every anonymous
# net (issue #1162) wherever a net name enters the JSON report
# (`nets[].name`, `devices[].nets[...]`, `parasitics.nets[].net`/`hub_net`,
# etc.) -- the bookkeeping spelling issue #1559's field-class table
# (`docs/cli/extract.md`) documents as not a stable contract across builds.
_ANONYMOUS_NET_NAME_RE = re.compile(r"^\\\$\d+$")
# The unanchored-at-the-end form of the above: the longest `\$<digits>` prefix
# of a string leaf, which is the only prefix :func:`_rewrite_net_name` can
# possibly rename (issue #3568).
_ANONYMOUS_NET_PREFIX_RE = re.compile(r"^\\\$\d+")


def _net_attachment_index(devices: list[Any]) -> dict[str, list[str]]:
    """``{net name: [<device>.<terminal>, ...]}`` for every string-named net a
    ``devices[]`` terminal touches, built in one pass so
    :func:`_net_attachment_key` is a dict lookup instead of a rescan of every
    device per net (issue #3568). Duplicates are kept: one device with two
    terminals on the same net contributes two entries."""
    index: dict[str, list[str]] = {}
    for device in devices:
        if not isinstance(device, dict):
            continue
        for terminal, terminal_net in (device.get("nets") or {}).items():
            if isinstance(terminal_net, str):
                index.setdefault(terminal_net, []).append(
                    f"{device.get('name')}.{terminal}"
                )
    return index


def _net_attachment_key(
    net_name: str,
    devices: list[Any],
    index: Mapping[str, list[str]] | None = None,
) -> str:
    """The sorted ``<device>.<terminal>`` attachment list for ``net_name``,
    read from this same report's already-built ``devices[]`` array -- the
    structural identity issue #1559 normalizes an anonymous net's unstable
    ``\\$<n>`` spelling to, mirroring the "resolve by structural identity,
    not the raw counter" convention in
    :func:`klayout_tools.extract_parasitics._net_identity_name`
    and the extraction driver's ``net_id``-keyed lookups
    for the *live* ``kdb.Net``/``kdb.Device`` objects, applied here instead
    to the already-serialized JSON report. Returns ``""`` for a net with no
    device terminal at all (real floating geometry, or a synthesized
    ground/substrate net) -- nothing to disambiguate by, so the caller
    leaves that net's original spelling untouched rather than fabricate a
    key that cannot be trusted to be unique.

    ``index`` (from :func:`_net_attachment_index` over the same ``devices``)
    makes the call O(attachments of this net) rather than O(all terminals).
    """
    if index is not None and isinstance(net_name, str):
        return ",".join(sorted(index.get(net_name, ())))
    attachments = sorted(
        f"{device.get('name')}.{terminal}"
        for device in devices
        if isinstance(device, dict)
        for terminal, terminal_net in (device.get("nets") or {}).items()
        if terminal_net == net_name
    )
    return ",".join(attachments)


def structural_net_name(name: str, attachment_key: str) -> str:
    """The counter-free name the canonical view gives ``name``: an anonymous
    ``\\$<n>`` net with a non-empty ``attachment_key`` (its sorted
    ``<device>.<terminal>`` list) becomes ``$anon<attachment_key>``; every
    other name is returned unchanged. Shared with
    ``parasitics.set_statistics``, which orders nets by it so the pair it picks
    does not depend on the ``\\$<n>`` counters."""
    if attachment_key and _ANONYMOUS_NET_NAME_RE.match(name):
        return f"$anon<{attachment_key}>"
    return name


def _anonymous_net_name_map(report: Mapping[str, Any]) -> dict[str, str]:
    """Build the ``{raw \\$<n> spelling: canonical structural name}`` map
    this report's own ``nets[]``/``devices[]`` arrays imply -- every
    anonymous net whose attachment list (see :func:`_net_attachment_key`) is
    non-empty maps to a name derived from that list; every other net (named
    or unresolvably anonymous) is absent from the map, i.e. left unchanged
    by :func:`_rewrite_net_name`.

    An ``--omit-nets`` report (issue #12481, ``nets_omitted: true``) has no
    rows to read the names from, so they come from ``devices[]`` instead.
    That is the same map: a net enters it only with a non-empty attachment
    list, and every such net is named on a ``devices[].nets`` terminal.
    """
    nets = report.get("nets")
    devices = report.get("devices")
    if not isinstance(nets, list) or not isinstance(devices, list):
        return {}
    name_map: dict[str, str] = {}
    index = _net_attachment_index(devices)
    names: Iterable[Any] = (
        index
        if report.get("nets_omitted") is True
        else (entry.get("name") for entry in nets if isinstance(entry, dict))
    )
    for name in names:
        if not isinstance(name, str) or not _ANONYMOUS_NET_NAME_RE.match(name):
            continue
        canonical = structural_net_name(name, _net_attachment_key(name, devices, index))
        if canonical != name:
            name_map[name] = canonical
    return name_map


def _rewrite_net_name(value: Any, name_map: Mapping[str, str]) -> Any:
    """Canonicalize a single report string that may *be* an anonymous net
    name, or may *start with* one followed by a suffix this module mints
    from it (a parasitics leg/hub/segment net, e.g. ``\\$3__t0``) -- returns
    ``value`` unchanged for anything else (not a string, or a string not
    built from a key in ``name_map``), except that text already spelled like
    a structural name is kept apart from the ones made here
    (:func:`~klayout_tools.extract_canonical_alias.as_written`).

    The suffix case requires a boundary check (the character immediately
    after the matched prefix must not be alphanumeric) so that renaming
    ``\\$3`` never also matches the unrelated net ``\\$31`` by accident.
    """
    if not isinstance(value, str):
        return value
    canonical = name_map.get(value)
    if canonical is not None:
        return canonical
    # Every ``name_map`` key is ``\\$<digits>``, so the only key a leaf can
    # start with (past the boundary rule) is its longest ``\\$<digits>``
    # prefix: any shorter digit prefix is followed by a digit, i.e. an
    # alphanumeric, and would be rejected below (issue #3568).
    if not name_map:
        return value
    if not value.startswith("\\$"):
        return as_written(value)
    match = _ANONYMOUS_NET_PREFIX_RE.match(value)
    if match is None:
        return value
    raw_name = match.group()
    canonical_name = name_map.get(raw_name)
    if canonical_name is None:
        return value
    boundary = value[len(raw_name) : len(raw_name) + 1]
    if boundary and boundary.isalnum():
        return value
    return canonical_name + value[len(raw_name) :]


def _memoized_attachment_sort_key(
    devices: list[Any], index: Mapping[str, list[str]]
) -> Callable[[Any], tuple[Any, str]]:
    """The ``(name, structural attachment key)`` sort key for the top-level
    ``nets[]`` re-sort in :func:`_canonicalize_extract_report_for_rerun_diff`,
    computing each distinct net name's key once per returned function
    (issue #8477). The key depends on the name alone, so entries sharing a
    name -- un-strapped same-labelled islands, the #765/#811 case -- share one
    computed key instead of each re-sorting that name's whole attachment list,
    which made the re-sort O(nets * attachments) on a flat extraction of
    un-strapped leaves. A non-string name skips the memo and takes the same
    uncached path as before."""
    attachment_keys: dict[str, str] = {}

    def sort_key(entry: Any) -> tuple[Any, str]:
        if not isinstance(entry, dict):
            return ("", "")
        name = entry.get("name", "")
        if isinstance(name, str):
            key = attachment_keys.get(name)
            if key is None:
                key = _net_attachment_key(name, devices, index)
                attachment_keys[name] = key
            return (name, key)
        return (name, _net_attachment_key(name, devices, index))

    return sort_key


def _canonicalize_extract_report_for_rerun_diff(
    report: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a deep copy of an extract ``--format json`` report with every
    field ``docs/cli/extract.md``'s field-class table (issue #1559)
    classifies as **bookkeeping** -- extractor-internal identifiers with no
    meaning outside the one run that produced them -- canonicalized so
    ``klt extract --check <report> --rerun`` stops reporting bookkeeping-only
    differences as ``status: "drifted"``:

    - strip every ``net_id`` recursively and the ``net_ids`` of each
      worst adjacent pair in the matched-set statistics. Within one run,
      :func:`~klayout_tools.extract_parasitics._inject_parasitics` indexes nets by
      cluster ID in ``nets_by_id``.
      :func:`~klayout_tools.extract._mom_ground_entry_for_crosscheck`
      matches that ID even when names collide.
      :func:`~klayout_tools.extract_parasitics._net_identity_name` normalizes the
      expanded name for use inside the circuit. Drop ``structural_id`` only from
      top-level net rows to keep pre-field reports comparable (#5735);
    - every anonymous ``\\$<n>`` net-name spelling is rewritten to the
      structural identity :func:`_anonymous_net_name_map` derives for it
      (that net's own sorted ``<device>.<terminal>`` attachment list), so
      two builds that assign the *same* net a *different* placeholder
      number compare equal;
    - ``nets[]``/``parasitics.nets[]`` -- whose extraction-time sort key is
      itself derived from the (possibly still-anonymous, pre-canonicalization)
      name -- are re-sorted by ``(canonical name, structural attachment
      key)``, so a pure reordering artifact of that unstable sort key does
      not itself register as drift. The structural attachment key (the same
      sorted ``<device>.<terminal>`` list :func:`_anonymous_net_name_map`
      derives an anonymous net's canonical name from) is also needed as a
      *tiebreaker* among two or more entries that legitimately share one
      ``name``/``net`` (e.g. several distinct, un-strapped islands with the
      identical layout label, issue #765/#811, which is exactly what
      ``net_id`` used to disambiguate before this function stripped it) --
      without it, two same-named entries would sort ambiguously and the
      list order between committed/fresh could itself register as
      (spurious) drift. ``single_terminal_nets[]``, also listed by raw net
      name, is re-sorted for the same reason.

    A genuine content change is never swallowed by this: a differing
    ``resistance_ohm``/``capacitance_ff``/device count/pin connection etc.
    survives both the ``net_id`` strip (a different field) and the name
    rewrite (canonicalization is a pure relabeling, not a value change), so
    :func:`~klayout_tools._report_verify.diff_verdict_fields` still reports
    it. The one ``warnings[]`` entry removed is the issue #11715 diagnostic
    for a ``label_layers`` override whose conductor the layout never draws:
    it postdates every report that carries such an override, and whether it
    fires is fixed by the ``file`` digest, the ``label_layers`` echo and the
    deck, which the diff still compares. The issue #11864 label diagnostics
    are undone the same way (see
    :func:`~klayout_tools.extract_unread_labels.restore_original_label_warnings`).

    Shared by evidence comparison, normalized hashing and the two dicts
    :func:`klayout_tools.extract.rerun_extract_report` diffs --
    the *embedded* ``fresh`` report in its response is always the real,
    un-normalized one, so a consumer inspecting it still sees the tool's
    actual current output verbatim.
    """
    name_map = _anonymous_net_name_map(report)
    renames = report.get("safe_spice_names")
    normalized = restore_original_label_warnings(
        strip_dangling_label_override_warnings(
            _strip_net_id_and_rewrite_names(report, name_map, isinstance(renames, dict))
        )
    )
    _canonicalize_safe_spice_names(
        normalized.get("safe_spice_names"), renames, name_map
    )
    _canonicalize_single_terminal_nets(normalized)
    # Issue #12481: `nets_omitted: false` says what a report predating the
    # key says by not carrying it, so the two compare equal. `true` stays.
    if normalized.get("nets_omitted") is False:
        del normalized["nets_omitted"]

    nets = normalized.get("nets")
    if isinstance(nets, list):
        for entry in nets:
            if isinstance(entry, dict):
                entry.pop("structural_id", None)
    devices = normalized.get("devices")
    if isinstance(nets, list) and isinstance(devices, list):
        index = _net_attachment_index(devices)
        normalized["nets"] = sorted(
            nets, key=_memoized_attachment_sort_key(devices, index)
        )

    parasitics = normalized.get("parasitics")
    if isinstance(parasitics, dict):
        _canonicalize_set_statistics(parasitics.get("set_statistics"))
        _canonicalize_unmodelled_overlaps(parasitics)
        _canonicalize_mom_cap_metal(parasitics)
        parasitics_nets = parasitics.get("nets")
        if isinstance(parasitics_nets, list):
            parasitics["nets"] = sorted(
                parasitics_nets,
                key=lambda entry: (
                    (
                        entry.get("net", ""),
                        parasitics_net_attachment_key(entry),
                    )
                    if isinstance(entry, dict)
                    else ("", "")
                ),
            )

    return normalized


def normalized_netlist_sha256(devices: list[Any], nets: list[Any]) -> str:
    """Issue #3407: SHA-256 hex digest of this run's flat ``devices[]`` /
    ``nets[]`` connectivity with KLayout's anonymous-net numbering
    normalized away -- the same ``net_id``/``structural_id`` strip,
    ``\\$<n>`` structural rewrite and ``(name, attachment key)`` re-sort
    :func:`_canonicalize_extract_report_for_rerun_diff` applies, serialized
    as sorted-key compact JSON. Unlike ``netlist_sha256`` (the written
    ``.spice`` bytes, which embed the ``$N`` counter) it is stable across
    ``klayout`` builds that only renumber anonymous nets; any real
    connectivity, device-parameter or net-name change alters it. Covers the
    flat netlist only (not ``--subcircuit`` decks or parasitics output).
    """
    canonical = _canonicalize_extract_report_for_rerun_diff(
        {"devices": devices, "nets": nets}
    )
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parasitics_net_attachment_key(entry: Mapping[str, Any]) -> str:
    """The sorted ``<device>.<terminal>`` attachment list a single
    ``parasitics.nets[]`` entry's own ``terminals[]`` already names --
    :func:`_canonicalize_extract_report_for_rerun_diff`'s sort tiebreaker
    for two entries sharing one ``net`` (see that function's docstring),
    built directly from the entry itself rather than re-deriving it from
    the top-level ``devices[]`` array the way :func:`_net_attachment_key`
    does for a top-level ``nets[]`` entry."""
    terminals = entry.get("terminals")
    if not isinstance(terminals, list):
        return ""
    return ",".join(
        sorted(
            f"{terminal.get('device')}.{terminal.get('terminal')}"
            for terminal in terminals
            if isinstance(terminal, dict)
        )
    )


def _unmodelled_overlap_sort_key(finding: Mapping[str, Any]) -> tuple[Any, ...]:
    """The order ``klt extract`` lists ``parasitics.unmodelled_overlaps[]`` in
    (issue #10570), read off one finding whose net names the walk above has
    already rewritten."""
    lower, upper = finding["lower"], finding["upper"]
    return (
        lower["net"],
        upper["net"],
        lower["metal_index"],
        upper["metal_index"],
        finding["area_um2"],
    )


def _canonicalize_unmodelled_overlaps(parasitics: dict[str, Any]) -> None:
    """Re-sort ``unmodelled_overlaps[]`` by its rewritten names, as
    ``parasitics.nets[]`` is re-sorted above (issue #10570): the list's
    extraction-time key starts with the net names, so two builds that number
    the same anonymous nets differently would list the same findings in a
    different order and the order alone would read as drift."""
    overlaps = parasitics.get("unmodelled_overlaps")
    if isinstance(overlaps, list):
        parasitics["unmodelled_overlaps"] = sorted(
            overlaps,
            key=lambda finding: (
                _unmodelled_overlap_sort_key(finding)
                if isinstance(finding, dict)
                else ("",)
            ),
        )


def _canonicalize_mom_cap_metal(parasitics: dict[str, Any]) -> None:
    """Drop a ``null`` ``mom_capacitor_metal``, so a report predating the key
    (issue #11794) compares equal to a fresh run with nothing to report, and
    re-sort a populated block's ``nets[]`` by its rewritten names, for the
    reason :func:`_canonicalize_unmodelled_overlaps` gives."""
    block = parasitics.get("mom_capacitor_metal")
    if block is None:
        parasitics.pop("mom_capacitor_metal", None)
    elif isinstance(block, dict) and isinstance(block.get("nets"), list):
        block["nets"] = sorted(block["nets"], key=lambda entry: str(entry.get("net")))


def _canonicalize_set_statistics(statistics: Any) -> None:
    """Drop per-run pair IDs and order exclusions by their rewritten names."""
    if not isinstance(statistics, dict):
        return
    for key in ("c_ff", "r_ohm", "delay_ps"):
        quantity = statistics.get(key)
        if not isinstance(quantity, dict):
            continue
        pair = quantity.get("worst_adjacent_pair")
        if isinstance(pair, dict):
            pair.pop("net_ids", None)
        excluded = quantity.get("excluded_nets")
        if isinstance(excluded, list):
            excluded.sort()


def _strip_net_id_and_rewrite_names(
    value: Any, name_map: Mapping[str, str], safe_names: bool = False
) -> Any:
    """Drop ``net_id`` keys recursively and rewrite anonymous names in string
    leaves. A row's ``spice_name`` is not a name to look up but the deck's
    spelling of that row's own net, so it is judged against the row
    (:func:`_canonical_row_alias`); ``safe_names`` says whether the deck was
    written with ``--safe-spice-names``."""
    if isinstance(value, dict):
        rewritten = {
            key: _strip_net_id_and_rewrite_names(val, name_map, safe_names)
            for key, val in value.items()
            if key != "net_id"
        }
        if "spice_name" in value:
            rewritten["spice_name"] = _canonical_row_alias(value, name_map, safe_names)
        return rewritten
    if isinstance(value, list):
        return [
            _strip_net_id_and_rewrite_names(item, name_map, safe_names)
            for item in value
        ]
    return _rewrite_net_name(value, name_map)


def _canonical_row_alias(
    row: Mapping[str, Any], name_map: Mapping[str, str], safe_names: bool
) -> Any:
    """The ``spice_name`` of a ``nets[]``/``devices[]`` row (named by
    ``name``) or a ``parasitics.nets[]`` row (named by ``net``), renamed with
    the row's own net. As written for a row whose name is not rewritten."""
    name = row.get("net", row.get("name"))
    canonical = _rewrite_net_name(name, name_map)
    if canonical == name:
        return row["spice_name"]
    return canonical_alias(name, row["spice_name"], canonical, safe_names=safe_names)


def _canonicalize_single_terminal_nets(normalized: dict[str, Any]) -> None:
    """Re-sort ``single_terminal_nets[]`` by its rewritten names: ``klt
    extract`` lists it by raw net name, so two builds that number the same
    anonymous nets differently list the same entries in a different order."""
    entries = normalized.get("single_terminal_nets")
    if isinstance(entries, list):
        normalized["single_terminal_nets"] = sorted(
            entries,
            key=lambda entry: (
                tuple(str(entry.get(key)) for key in ("net", "device", "terminal"))
                if isinstance(entry, dict)
                else ()
            ),
        )


def _canonicalize_safe_spice_names(
    block: Any, original: Any, name_map: Mapping[str, str]
) -> None:
    """The ``safe_spice_names`` block's ``nets`` map is keyed by the
    *original* names (issue #9207), and the walk above rewrites values, never
    dict keys -- so rebuild it here from ``original``, the block as the report
    carries it, and re-sort ``collisions``, which the same renumbering can
    reorder. ``devices`` and ``instances`` name no net, so they have none to
    rename.

    Each alias is judged against its own key (:func:`canonical_alias`),
    including those of the parasitics nets minted from an anonymous one
    (``\\$3__t0`` -> ``n_3__t0``)."""
    if not isinstance(block, dict) or not isinstance(original, dict):
        return
    mapping = original.get("nets")
    if isinstance(mapping, dict):
        block["nets"] = rebuilt = {}
        for name, alias in mapping.items():
            canonical = _rewrite_net_name(name, name_map)
            if canonical != name:
                alias = canonical_alias(name, alias, canonical, safe_names=True)
            rebuilt[canonical] = alias
    collisions = block.get("collisions")
    if isinstance(collisions, list):
        block["collisions"] = sorted(collisions, key=str)

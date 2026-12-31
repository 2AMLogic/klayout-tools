"""Slim the finished ``parasitics`` report block (issue #5816).

The slim report drops empty or constant fields and information already
carried by the SPEF file, such as coupling values and hub node names. It
summarizes the vertical, lateral and cross-layer role pairs from
``coupled[]`` in the global ``coupling_by_layer_pair`` histogram.

The SPEF writer and metrics builder consume the full block before
``extract_assemble.py`` applies this transformation.
"""

from __future__ import annotations

from typing import Any

#: The value ``parasitics.report_shape`` carries on a slimmed report. A
#: ``full`` report carries no ``report_shape`` key at all -- its shape is
#: the documented default, unchanged since before this flag existed.
SLIM_REPORT_SHAPE = "slim"

#: The per-net ``integrity`` sub-keys slim mode drops when they carry no
#: finding. ``capacitance`` is never in this set: the net's own
#: declared-vs-emitted reconciliation is per-net data the SPEF lacks.
_CONSTANT_INTEGRITY_SUBKEYS = (
    "open",
    "islands",
    "orphan_nodes",
    "suspicious_resistors",
    "short_candidates",
)

#: ``parasitics.nets[]`` fields the SPEF beside the report carries verbatim
#: (``coupled[]`` values) or through node naming (``hub_net``). The histogram
#: preserves the layer distribution before ``coupled[]`` is dropped.
_SPEF_CARRIED_NET_FIELDS = (
    "coupled",
    "hub_net",
)


def _integrity_subkey_is_constant(key: str, block: Any) -> bool:
    """Whether one per-net ``integrity`` sub-key carries no finding and no
    per-net detail worth keeping: the vacuous lumped-model constants.

    - ``open``: the star model's ``not_applicable`` verdict (a distributed
      net's real ``pass``/``open`` check stays).
    - every other key here: the zero-finding ``{count: 0, details: []}``
      shape (a net with an actual island/orphan/suspicious/short finding
      keeps its block, details included -- the top-level summary counts the
      finding but carries no detail of its own).
    """
    if not isinstance(block, dict):
        return False
    if key == "open":
        return block.get("status") == "not_applicable"
    return block.get("count", 1) == 0 and block.get("details", None) == []


def _slim_integrity(integrity: dict[str, Any]) -> dict[str, Any]:
    """Drop the constant per-net ``integrity`` sub-keys, keep the rest."""
    slimmed = dict(integrity)
    for key in _CONSTANT_INTEGRITY_SUBKEYS:
        if key in slimmed and _integrity_subkey_is_constant(key, slimmed[key]):
            del slimmed[key]
    return slimmed


def coupling_by_layer_pair_histogram(nets: list[dict[str, Any]]) -> dict[str, Any]:
    """Map each layer pair to its capacitor count and summed capacitance.

    Deduplicate the two copies of a capacitor using its unordered pair of
    net ids (``net_id``, falling back to the ``net`` name when a report
    carries none) and value -- two same-labelled islands can carry
    equal-valued capacitors that a name-keyed key would fold into one
    (issue #9516). Attribute the capacitor's full value to each vertical
    pair in ``levels``, to ``i/i`` for each index in ``lateral_levels``, and
    to each ``cross_layer_pairs`` entry (issue #11237, keyed ``"poly/<i>"``
    or ``"<i>/<j>"``) and each ``poly_pairs`` entry (issue #12312, adding
    ``"poly/poly"``). A multi-layer capacitor contributes to several
    buckets, so use the report scalars ``cc_count`` and
    ``total_coupling_capacitance_ff`` for totals.
    """
    histogram: dict[str, dict[str, Any]] = {}
    seen_pairs: set[tuple[Any, ...]] = set()
    for entry in nets:
        for coupled in entry.get("coupled") or ():
            capacitance_ff = coupled["capacitance_ff"]
            pair_key = (
                frozenset(
                    (
                        entry.get("net_id", entry["net"]),
                        coupled.get("net_id", coupled["net"]),
                    )
                ),
                capacitance_ff,
            )
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            layer_pairs = list(coupled.get("levels") or ())
            layer_pairs.extend(
                (level, level) for level in coupled.get("lateral_levels") or ()
            )
            layer_pairs.extend(coupled.get("cross_layer_pairs") or ())
            layer_pairs.extend(coupled.get("poly_pairs") or ())
            for lo, hi in layer_pairs:
                bucket = histogram.setdefault(
                    f"{lo}/{hi}", {"count": 0, "capacitance_ff": 0.0}
                )
                bucket["count"] += 1
                bucket["capacitance_ff"] += capacitance_ff
    for bucket in histogram.values():
        bucket["capacitance_ff"] = round(bucket["capacitance_ff"], 6)
    return histogram


def _slim_net_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """One ``parasitics.nets[]`` entry, slimmed.

    Copy-then-drop: unknown/additive keys (e.g. ``--resistance-graph``'s
    per-net ``resistance_graph`` block, which no SPEF carries) survive by
    default -- slim drops only the named SPEF-carried and empty/constant
    fields, never the catch-all rest.
    """
    slimmed = dict(entry)
    for key in _SPEF_CARRIED_NET_FIELDS:
        slimmed.pop(key, None)
    # Empty/constant model-shape fields: the distributed ladder's populated
    # ``terminals``/``segments``/``pin_order`` are per-net data no SPEF row
    # spells out, so only the empty lumped-model forms go.
    if not slimmed.get("terminals"):
        slimmed.pop("terminals", None)
    if not slimmed.get("segments"):
        slimmed.pop("segments", None)
    if slimmed.get("pin_order") is None:
        slimmed.pop("pin_order", None)
    integrity = slimmed.get("integrity")
    if isinstance(integrity, dict):
        slimmed["integrity"] = _slim_integrity(integrity)
    return slimmed


def slim_parasitics_report(parasitics: dict[str, Any]) -> dict[str, Any]:
    """The slim shape of a finished ``parasitics`` block (issue #5816).

    Returns a new top-level dict; the input (and every nested object on it
    that survives verbatim) is shared, not copied -- the caller drops its
    own reference to the full block when it swaps this one in. See the
    module docstring for what is dropped and why.
    """
    slimmed = dict(parasitics)
    slimmed["nets"] = [_slim_net_entry(entry) for entry in slimmed.get("nets") or ()]
    slimmed["coupling_by_layer_pair"] = coupling_by_layer_pair_histogram(
        parasitics.get("nets") or []
    )
    slimmed["report_shape"] = SLIM_REPORT_SHAPE
    return slimmed

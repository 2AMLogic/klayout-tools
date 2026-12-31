"""Net warnings, layer coverage, and parasitics deck gaps in extraction reports."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from itertools import combinations
from typing import TYPE_CHECKING, Any

from .decks import ExtractionDeck, ParasiticsDeck
from .decks.parasitics import POLY_ROLE, cross_layer_role_sort_key

if TYPE_CHECKING:
    from .decks.parasitics import CrossLayerRole


def _detect_merged_net_labels(nets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build the response's ``merged_net_labels[]`` array (issue #470).

    KLayout's ``Net.expanded_name()`` joins every distinct label found on one
    electrical net with ``,`` (e.g. two labels ``Y`` and ``OUT`` shorted
    together on layout come back as the single net name ``"Y,OUT"``,
    verified for issue #312's SPICE-instance-name-sanitization fix). That
    join is otherwise silent: `nets[]`' ``name`` field carries it, but
    nothing calls it out as the layout asserting a connectivity equality the
    caller may not have intended.

    Scans ``nets`` (the already-built ``nets[]`` array, so this reuses the
    same name this module reports elsewhere rather than re-querying the
    circuit) for any net whose name splits into 2+ parts on ``|`` -- the
    netlist-consistent spelling :func:`spice_safe_net_name` already rewrote
    ``nets[].name`` to (issue #696), matching the written SPICE netlist's own
    ``.SUBCKT``/instance-line node references. Returns one entry per match:
    ``{"net": "<full joined name>", "labels": ["Y", "OUT", ...]}`` -- ``net``
    is therefore a usable key into the written netlist, not a separately
    (comma-) spelled alias of it. Always a list; empty when no net carries
    multiple labels.

    Known limitation (heuristic, not exact): a label that legitimately
    contains a literal ``|`` is indistinguishable from a real multi-label
    collision by this substring split -- see docs/cli/extract.md's "Merged
    net labels" section.
    """
    merged: list[dict[str, Any]] = []
    for net in nets:
        name = net["name"]
        labels = name.split("|")
        if len(labels) < 2:
            continue
        merged.append({"net": name, "labels": labels})
    return merged


def detect_case_colliding_net_names(
    names: Iterable[str], *, fold: Callable[[str], str] = str.casefold
) -> list[list[str]]:
    """Group net names that are equal after case-folding but differ as written.

    ``klt lvs`` reads the written SPICE back case-insensitively, so two
    extracted nets named ``pb`` and ``PB`` come back as one net and show up
    downstream as a false ``net.merged``. Returns one sorted list of the
    distinct spellings per colliding group, groups ordered by folded name.
    Exact duplicates (the split-label case, :func:`_detect_split_net_labels`)
    are not collisions. Always a list; empty when nothing collides.

    ``fold`` is the case fold; a caller comparing spellings a SPICE reader will
    see passes an ASCII-only one (ngspice does not fold ``ß`` to ``ss``).
    """
    spellings: dict[str, set[str]] = {}
    for name in names:
        spellings.setdefault(fold(name), set()).add(name)
    return [sorted(group) for _, group in sorted(spellings.items()) if len(group) >= 2]


def _case_collision_warnings(nets: list[dict[str, Any]]) -> list[str]:
    """One warning string per case-fold net-name collision in ``nets[]``."""
    return [
        f"nets {', '.join(repr(n) for n in group)} differ only by case -- "
        "`klt lvs` reads the written netlist back case-insensitively and "
        "will merge them (a false net.merged); for a composed layout pass "
        "--hierarchical-cells with the placed-cell names "
        "(`<block id>__<cell name>`) to split the hierarchy -- see "
        "docs/cli/extract.md's 'Hierarchical output' section."
        for group in detect_case_colliding_net_names(n["name"] for n in nets)
    ]


def _detect_split_net_labels(nets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build the response's ``split_net_labels[]`` array (issue #3920).

    The inverse of :func:`_detect_merged_net_labels`: one drawn label text
    carried by 2+ distinct extracted nets, e.g. two unstrapped ``VDD``
    rails. Such nets share one ``name`` in ``nets[]`` and surface downstream
    only as ``VDD``/``VDD$1`` pins in the written netlist, which then show
    up in ``klt lvs`` as anonymous ``net.merged``/``net.split`` errors.

    Scans the already-built ``nets[]`` array, grouping ``net_id`` by each
    ``label_positions_um[].text`` (a label repeated on one net counts once).
    Returns one entry per label, sorted by label: ``{"label": str, "nets":
    [net_id, ...], "count": int}``. ``nets`` lists ``net_id`` (not ``name``,
    which is identical across the split nets). Always a list; empty when
    every label names exactly one net.
    """
    ids_by_label: dict[str, list[int]] = {}
    for net in nets:
        for text in {entry["text"] for entry in net["label_positions_um"]}:
            ids_by_label.setdefault(text, []).append(net["net_id"])
    return [
        {"label": label, "nets": sorted(ids), "count": len(ids)}
        for label, ids in sorted(ids_by_label.items())
        if len(ids) >= 2
    ]


def _split_net_label_warnings(split_net_labels: list[dict[str, Any]]) -> list[str]:
    """One warning string per ``split_net_labels[]`` entry (issue #3920).

    Kept out of ``run_extract`` so the cyclomatic-complexity ratchet
    (``scripts/check_complexity_baseline.py``) does not see the loop.
    """
    return [
        f"label '{entry['label']}' is drawn on {entry['count']} separate nets "
        f"(net_id {', '.join(str(i) for i in entry['nets'])}) -- the "
        "same-named nets are not connected in the layout (e.g. unstrapped "
        "supply rails), so the written netlist names them "
        f"'{entry['label']}', '{entry['label']}$1', ... -- "
        "see docs/cli/extract.md's 'Split net labels' section."
        for entry in split_net_labels
    ]


#: Every anonymous KLayout-synthesized net name reported anywhere in this
#: module's JSON (``devices[].nets[...]``, ``nets[].name``, etc.) has already
#: passed through :func:`spice_safe_net_name`, which backslash-escapes a
#: raw ``Net.expanded_name()`` leading ``$`` to match the written netlist's
#: own node spelling (issue #1162) -- so the *reported* prefix is ``\$``,
#: not KLayout's own raw ``$``.
_ANONYMOUS_NET_PREFIX = "\\$"


def _detect_unbiased_pmos_body_nets(
    devices: list[dict[str, Any]], deck: ExtractionDeck
) -> list[dict[str, Any]]:
    """Build the response's ``unbiased_pmos_body_nets[]`` array (issue #555).

    Scans the already-built ``devices[]`` array (so this reuses the exact
    terminal-net names ``_describe_devices`` already read off the netlist)
    for every PMOS device (``device["class"] == deck.pfet_class``) whose body
    terminal (``nets["b"]``) is an anonymous, KLayout-synthesized net --
    identified by ``Net.expanded_name()``'s own ``"$<n>"`` placeholder
    convention for a net with no drawn label, reported here already
    backslash-escaped to ``"\\$<n>"`` by :func:`spice_safe_net_name` (issue
    #1162, matching the written netlist's own node spelling -- the same
    convention ``tests/test_extract.py`` already asserts against, e.g.
    ``pfet["nets"]["b"].startswith("\\$")``). A *named* net -- including the
    deck's own synthesized global substrate net (e.g. ``"vsubs"``) -- never
    matches, so an NMOS body (tied via ``connect_global``) or a well-labelled
    PMOS body (a deck with a real ``well_label``/``tap`` layer, e.g. sky130)
    never appears here.

    Returns one entry per affected device, ``{"device": <device instance
    name>, "net": <anonymous net name>}``, sorted by device name for
    deterministic output (matching ``devices[]``/``nets[]``'s own sort
    discipline). Always a list; empty when no PMOS device's body net is
    anonymous.
    """
    unbiased: list[dict[str, Any]] = []
    for device in devices:
        if device["class"] != deck.pfet_class:
            continue
        body_net = device["nets"].get("b")
        if body_net is not None and body_net.startswith(_ANONYMOUS_NET_PREFIX):
            unbiased.append({"device": device["name"], "net": body_net})
    unbiased.sort(key=lambda entry: entry["device"])
    return unbiased


#: Terminal-name labels for a MOS-like device (identified below by the
#: presence of a ``"g"`` terminal key -- the one terminal name no other
#: recognised device class in this repo uses; see
#: :func:`_detect_single_terminal_nets`). Keyed by the same lower-cased
#: terminal name :func:`_describe_devices` already writes into
#: ``devices[].nets``.
_MOS_TERMINAL_KIND_LABELS = {"g": "gate", "s": "source", "d": "drain", "b": "body"}


def _detect_single_terminal_nets(
    devices: list[dict[str, Any]], nets: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Build the response's ``single_terminal_nets[]`` array (issue #596).

    Scans the already-built ``nets`` array (``_describe_nets``'s output,
    each carrying ``device_count`` -- literally ``Net.terminal_count()`` --
    and ``pin``) for every net with ``device_count == 1`` and ``pin: False``:
    a net that touches exactly one device terminal and is not a declared
    top-level pin. There is no DC path through such a node from anywhere
    else in the netlist -- ngspice reports ``singular matrix: check node
    <net>`` on it, several stages downstream of where the defect is
    structurally detectable. A gate terminal is the strongest form of this
    defect (a floating MOS input, essentially never intentional); a
    source/drain/body/resistor-style terminal can legitimately be a
    single-terminal net (e.g. an intentionally unterminated dummy's
    diffusion tie), so this reports every match but lets the caller (and
    the matching ``warnings[]`` prose below) weight ``terminal_kind ==
    "gate"`` more heavily than the rest.

    Cross-references the already-built ``devices`` array (mirroring
    :func:`_detect_unbiased_pmos_body_nets`'s reuse of the same terminal-net
    names ``_describe_devices`` already read off the netlist) to find the
    exact device/terminal that owns each flagged net -- a net's
    ``device_count`` disagreeing with the number of matching
    ``devices[].nets`` entries would mean the two already-built arrays
    disagree with each other, which should not happen; that net is skipped
    rather than guessed at.

    ``terminal_kind`` is ``"gate"``/``"source"``/``"drain"``/``"body"`` for a
    MOS-like device (identified by the presence of a ``"g"`` terminal on
    that device -- the one terminal name no other recognised device class in
    this repo's decks uses: drawn resistors/capacitors use ``"a"``/``"b"``
    (plus ``"w"`` for a bulk terminal), diodes use ``"a"``/``"c"``, bipolar
    devices use ``"c"``/``"b"``/``"e"``), else the literal terminal name
    (e.g. ``"a"``, ``"w"``) -- the "resistor-equivalent" case the issue
    calls out, reported as-is rather than guessed at with a device-specific
    label.

    Returns one entry per affected net, ``{"net": <net name>, "device": <owning
    device instance name>, "terminal": <lower-cased terminal key>,
    "terminal_kind": <str>}``, sorted by net name for deterministic output
    (matching ``nets[]``'s own sort discipline). Always a list; empty when
    every net either has zero or 2+ device terminals, or is a declared pin.
    """
    # net name -> (owning device name, terminal key) for every connected
    # device terminal, built once so a flagged net (device_count == 1) can be
    # traced back to the exact device/terminal without re-scanning `devices`
    # per net.
    owners: dict[str, list[tuple[str, str]]] = {}
    device_terminal_keys: dict[str, set[str]] = {}
    for device in devices:
        device_terminal_keys[device["name"]] = set(device["nets"].keys())
        for terminal_key, net_name in device["nets"].items():
            if net_name is None:
                continue
            owners.setdefault(net_name, []).append((device["name"], terminal_key))

    single_terminal: list[dict[str, Any]] = []
    for net in nets:
        if net["pin"] or net["device_count"] != 1:
            continue
        matches = owners.get(net["name"], [])
        if len(matches) != 1:
            continue
        device_name, terminal_key = matches[0]
        terminal_keys = device_terminal_keys.get(device_name, set())
        if "g" in terminal_keys:
            terminal_kind = _MOS_TERMINAL_KIND_LABELS.get(terminal_key, terminal_key)
        else:
            terminal_kind = terminal_key
        single_terminal.append(
            {
                "net": net["name"],
                "device": device_name,
                "terminal": terminal_key,
                "terminal_kind": terminal_kind,
            }
        )
    single_terminal.sort(key=lambda entry: entry["net"])
    return single_terminal


def _describe_layers_in_set(
    path: str, layer_set: frozenset[tuple[int, int]], *, invert: bool = False
) -> list[dict[str, Any]]:
    """Return the selected stream layers and their per-definition shape counts."""
    from ._layout import load_layout
    from .extract_layer_coverage import layers_in_set
    from .layers import LayersError

    return layers_in_set(load_layout(path, LayersError), layer_set, invert=invert)


def _describe_ignored_layers(path: str, deck: ExtractionDeck) -> list[dict[str, Any]]:
    """Build the response's ``ignored_layers[]`` array (issue #220).

    Returns the shape-bearing ``(layer, datatype)`` pairs that are *not* in
    ``deck.connectivity_layers`` -- geometry the extraction connectivity graph
    never reads. Each entry carries its stream ``shapes`` count so a consumer
    can judge whether the amount is material.

    See :func:`_describe_device_recognition_only_layers` for recognition-only layers.
    """
    return _describe_layers_in_set(path, deck.connectivity_layers, invert=True)


def _describe_device_recognition_only_layers(
    path: str, deck: ExtractionDeck
) -> list[dict[str, Any]]:
    """Build the response's ``device_recognition_only_layers[]`` array
    (issue #619).

    Returns the shape-bearing ``(layer, datatype)`` pairs in
    ``deck.device_recognition_only_layers`` -- layers the deck *reads* (for a
    ``bipolars``/``capacitors``/``resistors``/``diodes`` device-recognition
    role) but never treats as a ``metals``/``vias`` connectivity level, so
    shapes there are invisible to net-merging even though they are not
    "ignored" in the ``ignored_layers`` sense. Each entry carries its stream
    ``shapes`` count. This is the "read but not merged" counterpart to
    ``ignored_layers``'s "never read at all" -- see
    ``ExtractionDeck.device_recognition_only_layers``'s docstring for why the
    distinction matters (sky130's own met3/met4 hid a routing-connectivity
    gap behind this exact ambiguity before its ``metals`` stack grew to
    cover them too).
    """
    return _describe_layers_in_set(
        path, deck.device_recognition_only_layers, invert=False
    )


def _describe_parasitics_metal_gaps(
    deck: ExtractionDeck, parasitics_deck: ParasiticsDeck
) -> list[dict[str, Any]]:
    """Build the ``parasitics.metals_without_coefficient[]`` array (issue #547).

    ``_compute_parasitics`` walks ``parasitics_deck.metals`` index-aligned
    against ``deck.metals`` (the extraction deck's declared metal stack,
    index 0 = the bottom level) and silently contributes zero R/C for any
    stack level that has no coefficient -- either because
    ``parasitics_deck.metals`` is shorter than ``deck.metals`` (truncation)
    or the entry at that index is explicitly ``None``. Both are the same gap
    from a caller's perspective: the level's R and C are missing from every
    net's reported parasitics, with nothing else in the JSON to say so.

    Returns one entry per gap, ``{"metal_index": int, "layer": int,
    "datatype": int}`` (``metal_index`` is 0-based, matching ``deck.metals``
    and ``parasitics_deck.metals``' shared indexing -- index 0 is the deck's
    bottom-most metal level, e.g. gf180mcu's Metal1), sorted by
    ``metal_index``. Empty when every declared metal level has a coefficient
    -- the common case, and always true when ``--parasitics`` was not
    requested (callers only invoke this when ``parasitics_deck is not
    None``).
    """
    gaps: list[dict[str, Any]] = []
    for i, layer in enumerate(deck.metals):
        if i >= len(parasitics_deck.metals) or parasitics_deck.metals[i] is None:
            gaps.append({"metal_index": i, "layer": layer[0], "datatype": layer[1]})
    return gaps


def _describe_parasitics_overlap_gaps(
    deck: ExtractionDeck, parasitics_deck: ParasiticsDeck
) -> list[dict[str, Any]]:
    """Build the ``parasitics.overlap_pairs_without_coefficient[]`` array
    (issue #760) -- the ``metals_without_coefficient``-style (#547) gap
    report for the vertical-overlap coupling coefficient family.

    ``_compute_parasitics`` walks ``parasitics_deck.metal_overlaps``
    index-aligned against **adjacent pairs** of ``deck.metals`` (pair ``i``
    is between metal levels ``i`` and ``i+1``) and silently contributes zero
    coupling capacitance for any adjacent pair that has no coefficient --
    either because ``metal_overlaps`` is shorter than ``len(deck.metals) -
    1`` (truncation, including the empty-tuple default every deck starts
    from) or the entry at that pair index is explicitly ``None``. Both are
    the same gap from a caller's perspective: that pair's area still charges
    to ground in full, exactly as if this feature did not exist, with
    nothing else in the JSON to say so -- a silent zero, not a silent
    approximation.

    Returns one entry per gap, ``{"lower_metal_index": int, "upper_metal_index":
    int, "lower_layer": int, "lower_datatype": int, "upper_layer": int,
    "upper_datatype": int}`` (0-based, matching ``deck.metals``' indexing --
    pair index 0 is between the deck's bottom two metal levels), sorted by
    ``lower_metal_index``. Empty when every declared adjacent metal-level
    pair has a coupling coefficient -- true for both shipped decks today
    (each curates one coefficient per adjacent pair its ``metals`` stack
    declares), and always true when ``--parasitics`` was not requested
    (callers only invoke this when ``parasitics_deck is not None``). A deck
    with fewer than two metal levels declared has no adjacent pair at all,
    so this is always empty for it, matching ``deck.metals`` having no
    consecutive-index pair to check.
    """
    gaps: list[dict[str, Any]] = []
    for i in range(len(deck.metals) - 1):
        if (
            i >= len(parasitics_deck.metal_overlaps)
            or parasitics_deck.metal_overlaps[i] is None
        ):
            lower_layer = deck.metals[i]
            upper_layer = deck.metals[i + 1]
            gaps.append(
                {
                    "lower_metal_index": i,
                    "upper_metal_index": i + 1,
                    "lower_layer": lower_layer[0],
                    "lower_datatype": lower_layer[1],
                    "upper_layer": upper_layer[0],
                    "upper_datatype": upper_layer[1],
                }
            )
    return gaps


def _describe_parasitics_cross_layer_gaps(
    deck: ExtractionDeck, parasitics_deck: ParasiticsDeck
) -> list[dict[str, Any]]:
    """Build the ``parasitics.cross_layer_pairs_without_coefficient[]`` array
    (issue #11237) -- the ``overlap_pairs_without_coefficient``-style gap
    report for the cross-layer lateral coupling coefficient family.

    The cross-layer pass charges facing edges between two nets on two
    different conductor roles only where ``parasitics_deck.
    cross_layer_sidewalls`` curates a row for that role pair; every other
    pair contributes nothing, and nothing else in the JSON says so. The
    list names each uncurated pair among the roles the pass can couple --
    poly, ``sub_metals`` and metal levels that have ground coefficients or
    appear in a cross-layer row.

    Returns one ``{"role_a", "role_b", "layer_a", "datatype_a", "layer_b",
    "datatype_b"}`` entry per gap, ``role_a``/``role_b`` in canonical order
    (``"poly"``, then ``sub_metals`` names, then ascending metal indices: the
    order :func:`~klayout_tools.decks.parasitics.cross_layer_role_sort_key` defines)
    and the list sorted the same way. A deck-level statement independent of
    the layout, like its two siblings; empty only when every pair has a
    row, which no built-in deck reaches.
    """
    cross_roles = parasitics_deck.cross_layer_roles
    layers: dict[CrossLayerRole, tuple[int, int]] = {
        i: layer
        for i, (layer, rc) in enumerate(
            zip(deck.metals, parasitics_deck.metals, strict=False)
        )
        if rc is not None or i in cross_roles
    }
    poly_model = parasitics_deck.poly or parasitics_deck.poly_capacitance
    if poly_model is not None or POLY_ROLE in cross_roles:
        layers[POLY_ROLE] = deck.poly
    for rc, level in zip(parasitics_deck.sub_metals, deck.sub_metals, strict=False):
        if rc is not None or level.name in cross_roles:
            layers[level.name] = level.layer
    roles = sorted(layers, key=cross_layer_role_sort_key)
    curated = {row.roles for row in parasitics_deck.cross_layer_sidewalls}
    return [
        {
            "role_a": role_a,
            "role_b": role_b,
            "layer_a": layers[role_a][0],
            "datatype_a": layers[role_a][1],
            "layer_b": layers[role_b][0],
            "datatype_b": layers[role_b][1],
        }
        for role_a, role_b in combinations(roles, 2)
        if (role_a, role_b) not in curated
    ]


def _critical_net_coupling_fields(
    deck: ExtractionDeck, parasitics_deck: ParasiticsDeck, critical_nets_requested: bool
) -> dict[str, Any]:
    """The ``--critical-net`` coupling passes' deck-level fields, to
    ``update`` a ``parasitics`` block with.

    ``lateral_coupling`` (issue #5742) is the same-layer lateral pass's
    machine-readable capability signal: ``"computed"`` when the deck curates
    a ``metal_sidewalls`` coefficient, ``"unmodelled"`` when it curates none,
    ``None`` when no critical-net selection was requested (requested-ness,
    not matched-ness; full contract in docs/cli/extract.md). It reads the
    same ``has_sidewall`` predicate as the deck's "no lateral coupling
    coefficient" warning.

    ``cross_layer_pairs_without_coefficient`` (issue #11237) is
    :func:`_describe_parasitics_cross_layer_gaps`, present only for a run
    that requested critical nets -- the only runs the cross-layer pass runs
    in -- so a run without one keeps its pre-#11237 report exactly. No
    warning mirrors it: with no built-in deck curating a coefficient, one
    would fire on every such run.
    """
    fields: dict[str, Any] = {
        "lateral_coupling": (
            ("computed" if parasitics_deck.has_sidewall else "unmodelled")
            if critical_nets_requested
            else None
        )
    }
    if critical_nets_requested:
        fields["cross_layer_pairs_without_coefficient"] = (
            _describe_parasitics_cross_layer_gaps(deck, parasitics_deck)
        )
    return fields

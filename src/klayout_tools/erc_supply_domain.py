"""GF180 deep-well supply-domain ERC: ``DF.15a`` / ``DF.15b`` (issue #8931).

The gf180mcu design-rule manual (7.5 Comp) marks two rows "This rule can be
detected by ERC, not by DRC":

- ``DF.15a`` -- ``[(NCOMP AND DNWELL AND Dualgate) AND (NOT LVPWELL)]`` can
  only be connected to 5V/6V VDD.
- ``DF.15b`` -- ``[(NCOMP AND DNWELL) AND (NOT Dualgate) AND (NOT LVPWELL)]``
  can only be connected to 3.3V VDD.

Both are net-level statements. The geometry says *where* a deep N-well's n+
regions are; only the caller knows which net name is which supply. A layout
can therefore match its schematic and its LVS reference while a DNWELL is
tied to a switched or pumped net, and no geometry-only check can see it.
This module resolves each predicate to the net that contacts it and compares
that net with the caller-declared ``rail_bindings`` fragment of the ``klt
erc`` spec::

    "rail_bindings": {"vdd_3v3": "VDD", "vdd_5v6v": "VDDX"}

Properties, each load-bearing:

- **Byte-identical when omitted.** A spec without ``rail_bindings`` reaches
  none of this: no finding, no coverage entry, no report key.
- **No second extractor.** The contacted net is read off the primary
  ``LayoutToNetlist`` graph with ``probe_net``, at the centre of each
  Contact cut on the NCOMP, on the deck's Metal1 -- the layer the deck's
  ``contact`` lands diffusion on. The spec must declare a role there;
  otherwise the work is *skipped*, never passed.
- **Three net states.** A contacted net whose label set holds the bound
  rail is the confirmed allowed supply: no finding, coverage ``checked``. A
  labelled net that is not the rail is a ``wrong_rail`` finding. A net with
  no label, or no net resolved at all, is ``net_unnamed`` / ``net_unresolved``
  -- a finding too, because an unconfirmed assignment must not read as a
  pass.
- **A marked 10 V device is never decided.** The two rows name only the
  3.3 V and 5 V/6 V columns. An NCOMP that interacts with one of the deck's
  10 V device markers (MVSD, MVPSD, LDMOS_XTOR) is recorded as ``skipped``
  work with reason ``mv_device_unresolved``, so the connectivity scope reads
  ``clean_partial`` instead of passing or failing a rule whose meaning for
  that device the public manual does not state.

The ``rail_bindings`` key is additive: no ``schema_version`` bump (see
``erc.py``'s ``SCHEMA_VERSION`` note). The finding rule id and the coverage
entries are value-set additions, reachable only from a spec that declares
the fragment.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ._layout import ActiveIndex
from ._layout import region as _region
from ._paths import ANNOTATION_KEY, reject_unknown_keys
from .coverage import work_id
from .decks import ExtractionDeck, get_extraction_deck, get_layer_names
from .erc_spec import ErcError

#: The ``erc_findings[].rule`` of every finding this module emits, and the
#: ``erc_coverage`` work domain of its entries.
RULE_ID = "erc.supply_domain"

#: The one deck whose layer numbers this check knows: DF.15a/DF.15b are
#: gf180mcu rules, and ``--deck`` is what selects a curated extraction deck
#: (``--pdk`` selects only the antenna-ratio table).
DECK_NAME = "gf180mcu"

#: The spec's top-level key this module reads; `erc.py` adds it to the keys
#: the spec parser accepts, the way `floating_gate_allowed` is added.
RAIL_BINDING_KEY = "rail_bindings"

#: ``rail_bindings`` keys, each the foundry row it binds.
DOMAIN_3V3 = "vdd_3v3"
DOMAIN_5V6V = "vdd_5v6v"
RAIL_BINDING_KEYS = (DOMAIN_3V3, DOMAIN_5V6V)
_FOUNDRY_ROW = {DOMAIN_3V3: "DF.15b", DOMAIN_5V6V: "DF.15a"}
_RAIL_LABEL = {DOMAIN_3V3: "3.3 V VDD", DOMAIN_5V6V: "5V/6V VDD"}

# gf180mcu layers the two predicates are written in.
_COMP = (22, 0)
_NPLUS = (32, 0)
_DNWELL = (12, 0)
_LVPWELL = (204, 0)
_DUALGATE = (55, 0)

#: ``erc.supply_domain`` finding ``net_state``: the contacted net is named
#: and is not the bound rail (a switched or pumped net).
STATE_WRONG_RAIL = "wrong_rail"
#: ``net_state``: the contacted net carries no label, so the bound rail
#: cannot be confirmed. One of the two *unknown* states.
STATE_NET_UNNAMED = "net_unnamed"
#: ``net_state``: no contacted net resolves through the declared stackup
#: (no Contact cut on the NCOMP reaches a declared conductor). The other
#: unknown state.
STATE_NET_UNRESOLVED = "net_unresolved"

#: ``erc_coverage.skipped[].reason``: the NCOMP interacts with a 10 V device
#: marker, and the manual's row does not say which supply applies.
REASON_MV_DEVICE_UNRESOLVED = "mv_device_unresolved"
#: ``erc_coverage.skipped[].reason``: the spec declares no stackup role on
#: the layer that contacts NCOMP, so no net can be resolved.
REASON_CONTACT_LAYER_NOT_DECLARED = "contact_layer_not_declared"
#: ``erc_coverage.inapplicable[].reason``: NCOMP of an unbound row exists,
#: and the spec named no rail to grade it against.
REASON_RAIL_NOT_BOUND = "rail_not_bound"
#: ``erc_coverage.inapplicable[].reason``: a bound row whose predicate
#: selects no geometry in this stream.
REASON_NO_CHECKABLE_GEOMETRY = "no_checkable_geometry"


@dataclass
class SupplyDomainOutcome:
    """What :func:`run_supply_domain` measured; every list empty when the
    spec declares no ``rail_bindings``."""

    findings: list[dict[str, Any]] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    inapplicable: list[dict[str, Any]] = field(default_factory=list)


def parse_rail_bindings(spec: dict[str, Any], spec_path: str) -> dict[str, str]:
    """The optional top-level ``rail_bindings`` spec key (issue #8931): the
    net allowed on each foundry domain, ``{"vdd_3v3": <net>,
    "vdd_5v6v": <net>}``. Either key may be omitted; naming neither is the
    unfalsifiable "bound nothing" shape, so it is rejected. Omitting the
    fragment leaves the check disabled.

    Validated as strictly as every other optional key (present but malformed
    is a spec error); the net names are the caller's word, checked against
    nothing, exactly like ``ties[].net``.
    """
    if RAIL_BINDING_KEY not in spec:
        return {}
    raw = spec[RAIL_BINDING_KEY]
    if not isinstance(raw, dict):
        raise ErcError(f"spec '{spec_path}': rail_bindings must be a JSON object")
    reject_unknown_keys(raw, RAIL_BINDING_KEYS, spec_path, "rail_bindings", ErcError)
    bindings: dict[str, str] = {}
    for key, name in raw.items():
        if key == ANNOTATION_KEY:  # inert (#2822): never a binding
            continue
        if not isinstance(name, str) or not name.strip():
            raise ErcError(
                f"spec '{spec_path}': rail_bindings.{key} must be a non-empty net name"
            )
        bindings[key] = name.strip()
    if not bindings:
        raise ErcError(
            f"spec '{spec_path}': rail_bindings must name at least one of "
            f"{', '.join(RAIL_BINDING_KEYS)}"
        )
    return bindings


def run_supply_domain(
    layout: Any,
    top_cell: Any,
    deck: str | None,
    l2n: Any,
    stackup: list[dict[str, Any]],
    rail_bindings: dict[str, str],
) -> SupplyDomainOutcome:
    """Grade DF.15a/DF.15b over the primary connectivity graph ``l2n``.

    ``deck`` must name :data:`DECK_NAME` once ``rail_bindings`` is declared:
    the predicates are written in gf180mcu layer numbers that only the
    curated deck supplies, so anything else is a clean :class:`ErcError`
    naming the missing flag rather than a report that silently omits the
    requested check. ``stackup`` is the validated spec entries (``layer`` a
    ``(layer, datatype)`` pair).
    """
    if not rail_bindings:
        return SupplyDomainOutcome()
    if deck != DECK_NAME:
        got = "no --deck" if deck is None else repr(deck)
        raise ErcError(
            "rail_bindings checks the gf180mcu ERC rules DF.15a/DF.15b, so it "
            f"needs --deck {DECK_NAME} (got {got})"
        )
    return _evaluate(
        layout, top_cell, get_extraction_deck(DECK_NAME), l2n, stackup, rail_bindings
    )


@dataclass(frozen=True)
class _Context:
    """What every NCOMP instance is graded against."""

    # The deck's device-marker layers and their display labels, and each
    # marker's drawn region.
    markers: dict[tuple[int, int], str]
    marker_regions: dict[tuple[int, int], Any]
    mv_markers: frozenset[tuple[int, int]]
    # The contacted nets of one NCOMP region; `None` only when the spec
    # declares no conductor the NCOMP can be followed through, in which case
    # no instance is graded and `missing` says what the skip is missing.
    resolve: Callable[[Any], list[Any]] | None
    missing: str


def _instances(layout: Any, top_cell: Any) -> dict[str, list[tuple[Any, Any]]]:
    """Pair each row's clipped instance with the continuous diffusion it contacts."""
    import klayout.db as kdb

    ncomp = _region(layout, top_cell, _COMP) & _region(layout, top_cell, _NPLUS)
    ncomp = (ncomp & _region(layout, top_cell, _DNWELL)) - _region(
        layout, top_cell, _LVPWELL
    )
    dualgate = ActiveIndex(_region(layout, top_cell, _DUALGATE))
    instances: dict[str, list[tuple[Any, Any]]] = {
        domain: [] for domain in RAIL_BINDING_KEYS
    }
    for polygon in ncomp.each_merged():
        diffusion = kdb.Region(polygon)
        inside = dualgate.intersect(diffusion)
        for domain, region in ((DOMAIN_5V6V, inside), (DOMAIN_3V3, diffusion - inside)):
            instances[domain].extend(
                (kdb.Region(piece), diffusion) for piece in region.each_merged()
            )
    return instances


def _marker_layers(deck: ExtractionDeck) -> set[tuple[int, int]]:
    """Every device-recognition marker the deck declares on a device that
    can sit on diffusion."""
    layers = {diode.marker for diode in deck.diodes}
    layers.update(b.marker for b in deck.bipolars if isinstance(b.marker, tuple))
    for flavour in deck.mos_flavours:
        layers.add(flavour.marker)
        if flavour.drain_marker is not None:
            layers.add(flavour.drain_marker)
    layers.update(entry.marker for entry in deck.unsupported_device_markers)
    layers.update(entry.marker for entry in deck.mos_capacitors)
    return layers


def _mv_markers(deck: ExtractionDeck) -> frozenset[tuple[int, int]]:
    """The deck's 10 V device markers: its ``10v*`` MOS flavours and its
    ``ldmos`` markers. Deliberately not a flavour's ``and_markers`` -- the
    ``10v0_asym_p`` entry lists DNWELL there, which every NCOMP of this
    check sits in."""
    markers = {
        flavour.marker
        for flavour in deck.mos_flavours
        if flavour.flavour.startswith("10v")
    }
    markers.update(
        entry.marker
        for entry in deck.unsupported_device_markers
        if entry.kind == "ldmos"
    )
    return frozenset(markers)


def _contact_resolver(
    layout: Any,
    top_cell: Any,
    deck: ExtractionDeck,
    l2n: Any,
    stackup: list[dict[str, Any]],
) -> Callable[[Any], list[Any]] | None:
    """A function returning the distinct nets contacting one NCOMP region,
    or ``None`` when ``stackup`` declares no role on ``deck.metals[0]``.

    Follows the path the deck's own connectivity uses for diffusion: a
    Contact cut on the NCOMP, landed on Metal1. Each cut's centre is probed
    on the primary graph, so the net is the one every other ``klt erc``
    rule already names -- no second extraction. ``probe_net`` accepts only
    the registered layer itself, hence ``polygons_by_name`` on the role that
    was registered rather than a fresh ``Region`` of the same drawn layer.
    """
    metal = deck.metals[0]
    role = next((entry["name"] for entry in stackup if entry["layer"] == metal), None)
    if role is None:
        return None
    metal_region = l2n.polygons_by_name(role)
    cuts = _region(layout, top_cell, deck.contact)

    def resolve(diffusion: Any) -> list[Any]:
        nets: dict[int, Any] = {}
        for cut in (diffusion & cuts).each():
            net = l2n.probe_net(metal_region, cut.bbox().center())
            if net is not None:
                nets.setdefault(net.cluster_id, net)
        return list(nets.values())

    return resolve


def _instance_id(bbox: Any, seen: dict[str, int]) -> str:
    """``ncomp@<left>,<bottom>,<right>,<top>`` in raw database units, the
    ``bbox`` convention; a second polygon with the same box is suffixed."""
    base = f"ncomp@{bbox.left},{bbox.bottom},{bbox.right},{bbox.top}"
    seen[base] = seen.get(base, 0) + 1
    return base if seen[base] == 1 else f"{base}#{seen[base]}"


def _finding_for(
    domain: str,
    instance_id: str,
    bbox: Any,
    rail: str,
    state: str,
    net: str | None,
    markers: list[str],
) -> dict[str, Any]:
    """One ``erc.supply_domain`` finding: the uniform finding shape plus
    ``foundry_rule`` / ``instance`` / ``bound_rail`` / ``net_state`` /
    ``device_markers``."""
    from .erc import _bbox_dict, _finding

    row = _FOUNDRY_ROW[domain]
    subject = f"NCOMP in DNWELL outside LVPWELL ({row}, instance {instance_id})"
    bound = f"the declared {_RAIL_LABEL[domain]} rail {rail!r}"
    if state == STATE_WRONG_RAIL:
        description = f"{subject} is connected to net {net!r}, not {bound}"
    elif state == STATE_NET_UNNAMED:
        description = (
            f"{subject} is connected to an unnamed net, so {bound} is unconfirmed"
        )
    else:
        description = (
            f"{subject} has no Contact cut to a declared conductor, "
            f"so {bound} is unconfirmed"
        )
    finding = _finding(
        RULE_ID,
        description,
        net=net,
        layer=f"{_COMP[0]}/{_COMP[1]}",
        bbox=_bbox_dict(bbox),
    )
    finding.update(
        foundry_rule=row,
        instance=instance_id,
        bound_rail=rail,
        net_state=state,
        device_markers=markers,
    )
    return finding


def _grade_instance(
    outcome: SupplyDomainOutcome,
    domain: str,
    instance: Any,
    diffusion: Any,
    instance_id: str,
    rail: str,
    context: _Context,
) -> bool:
    """Return whether this instance contributed to the row's checked coverage."""
    touched = [
        (layer, label)
        for layer, label in sorted(context.markers.items())
        if not (instance & context.marker_regions[layer]).is_empty()
    ]
    names = [label for _, label in touched]
    mv = [label for layer, label in touched if layer in context.mv_markers]
    if mv:
        row = _FOUNDRY_ROW[domain]
        outcome.skipped.append(
            {
                "id": work_id(RULE_ID, row, "instance", instance_id),
                "reason": REASON_MV_DEVICE_UNRESOLVED,
                "missing": [
                    f"the foundry's {row} interpretation for 10 V devices "
                    f"({', '.join(mv)})"
                ],
            }
        )
        return False
    if context.resolve is None:
        return False
    nets = context.resolve(diffusion)
    bbox = instance.bbox()
    if not nets:
        outcome.findings.append(
            _finding_for(
                domain, instance_id, bbox, rail, STATE_NET_UNRESOLVED, None, names
            )
        )
    for net in nets:
        if not net.name or rail not in net.expanded_name().split(","):
            state = STATE_WRONG_RAIL if net.name else STATE_NET_UNNAMED
            outcome.findings.append(
                _finding_for(
                    domain, instance_id, bbox, rail, state, net.name or None, names
                )
            )
    return True


def _grade_domain(
    outcome: SupplyDomainOutcome,
    domain: str,
    instances: list[tuple[Any, Any]],
    rail: str | None,
    context: _Context,
) -> None:
    """Record one row's work in ``outcome`` -- what was checked, or why
    nothing was."""
    row = _FOUNDRY_ROW[domain]
    if rail is None:
        if instances:
            outcome.inapplicable.append(
                {"id": work_id(RULE_ID, row), "reason": REASON_RAIL_NOT_BOUND}
            )
        return
    identity = work_id(RULE_ID, row, rail)
    if not instances:
        outcome.inapplicable.append(
            {"id": identity, "reason": REASON_NO_CHECKABLE_GEOMETRY}
        )
        return
    if context.resolve is None:
        outcome.skipped.append(
            {
                "id": identity,
                "reason": REASON_CONTACT_LAYER_NOT_DECLARED,
                "missing": [context.missing],
            }
        )
    seen: dict[str, int] = {}
    decided = False
    for instance, diffusion in instances:
        decided |= _grade_instance(
            outcome,
            domain,
            instance,
            diffusion,
            _instance_id(instance.bbox(), seen),
            rail,
            context,
        )
    if decided:
        outcome.checked.append(identity)


def _evaluate(
    layout: Any,
    top_cell: Any,
    deck: ExtractionDeck,
    l2n: Any,
    stackup: list[dict[str, Any]],
    rail_bindings: dict[str, str],
) -> SupplyDomainOutcome:
    outcome = SupplyDomainOutcome()
    layers = _marker_layers(deck)
    names = get_layer_names(DECK_NAME)
    metal = deck.metals[0]
    context = _Context(
        markers={
            layer: f"{names.get(layer, 'marker')} {layer[0]}/{layer[1]}"
            for layer in sorted(layers)
        },
        marker_regions={layer: _region(layout, top_cell, layer) for layer in layers},
        mv_markers=_mv_markers(deck),
        resolve=_contact_resolver(layout, top_cell, deck, l2n, stackup),
        missing=(
            f"a stackup role on {names.get(metal, 'metal')} {metal[0]}/{metal[1]}, "
            "the layer that contacts NCOMP through the deck's Contact"
        ),
    )
    instances = _instances(layout, top_cell)
    for domain in RAIL_BINDING_KEYS:
        _grade_domain(
            outcome, domain, instances[domain], rail_bindings.get(domain), context
        )
    outcome.findings.sort(
        key=lambda f: (f["foundry_rule"], f["instance"], f["net_state"], f["net"] or "")
    )
    return outcome

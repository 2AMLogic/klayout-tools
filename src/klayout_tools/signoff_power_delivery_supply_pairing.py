"""T1 item 11's LVS supply-pairing test ("Power delivery (structural)").

Split out of ``signoff_power_delivery.py`` (issue #9563) following the
precedent of ``signoff_power_delivery_substrate.py`` (#5346) and
``signoff_power_delivery_tie_coverage.py`` (#6987): the parent is an
oversized file the per-file size ratchet (``scripts/README.md``) does not
let grow, so :func:`_lvs_reference_carries_supplies` -- the
analog/full-custom branch's LVS half -- moved here together with the
extension that issue gives it, keeping its signature (the optional third
argument aside) and its behaviour. Issue #11147 adds the analog branch that
reads it (:func:`_analog_branch_reason`) and the two reasons that branch
renders.

`docs/cli/erc.md` documents ``nets[].same_net_as`` as *the* way to declare a
deliberate tie between a sub-block's supply port name and the assembly's
name for the same node (issue #2463). The pairing test used to require every
declared supply to appear in the cited report's ``net_correspondence``
under its own name, and a row's ``layout`` field lists only the labels that
net carries -- for a top-level supply pin, the pin name alone. So the alias
was in no row, and the documented form graded worse than the plainer spec
that never mentions it. A declared supply is now proven through its tie
group (:func:`_paired_through_same_net_as`).

Item 11's ERC half reads the tie group back through the same closure
(:func:`_closed_over_tie_groups`, issue #9576): the pairing proves a supply
through any paired name of its group, so an undrawn tie anywhere in that
group -- a signal-to-signal link included -- has to block first
(``signoff_power_delivery._erc_supply_findings``).

**Why the closure is local rather than `klt erc`'s own.** `klt erc` closes
over the same declarations (``erc_ties._declared_same_net_pairs`` /
``_same_net_group_ids``) for its short and substrate rules. Importing them
here would be a cross-group private import (``signoff`` -> ``erc``) with no
declared edge, which ``scripts/check_import_boundaries.py`` refuses: verb
modules stand alone rather than share private helpers
(`docs/ARCHITECTURE.md`). ``tests/test_signoff_power_delivery_supply_pairing``
pins this closure to that one instead, so the two cannot drift apart.
"""

from __future__ import annotations

from typing import Any


def _erc_spec_same_net_as(document: dict[str, Any]) -> dict[str, str]:
    """A `klt erc` spec document's ``nets[].same_net_as`` declarations, as
    ``{name: the declared entry it is one net with}`` -- ``{}`` for a spec
    that declares none.

    Read off every ``nets[]`` entry whatever its ``kind``, because the
    relation is declared about the pairing, not the kind. Only a string
    naming another entry is a declaration: omitted or ``null`` is the
    undeclared form a generator that emits the key unconditionally writes,
    and anything else is nothing a `klt erc` run ever accepted
    (``erc_spec._parse_same_net_as`` rejects it). The document is read as
    written, never re-validated, exactly like the ``supply_nets`` list this
    sits beside in
    :func:`~klayout_tools.signoff_power_delivery._erc_supply_spec`.
    """
    return {
        entry["name"]: entry["same_net_as"]
        for entry in document.get("nets") or []
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and entry["name"]
        and isinstance(entry.get("same_net_as"), str)
        and entry["same_net_as"]
    }


def _same_net_groups(same_net_as: dict[str, str]) -> dict[str, frozenset[str]]:
    """Which declared names are one *intended* net: every name a
    ``nets[].same_net_as`` declaration mentions, mapped to the whole set of
    names it is declared one net with, itself included.

    The relation is pairwise on paper and not in meaning -- ``B ~ A`` and
    ``C ~ A`` assert that A, B and C are all one electrical net -- so both
    directions of every declaration are followed to the closure, exactly as
    `klt erc` reads the same declarations (``erc_ties._same_net_group_ids``,
    which a test pins this to). A name no declaration mentions is absent,
    i.e. a group of its own.
    """
    groups: dict[str, set[str]] = {}
    for name, other in same_net_as.items():
        members = groups.get(name, {name}) | groups.get(other, {other})
        for member in members:
            groups[member] = members
    return {name: frozenset(members) for name, members in groups.items()}


def _closed_over_tie_groups(names: set[str], same_net_as: dict[str, str]) -> set[str]:
    """``names`` -- upper-cased -- widened by the declared ties: every name
    that shares a ``nets[].same_net_as`` tie group with one of them, the
    names themselves included.

    One closure for both halves of item 11, so they cannot read different
    tie sets (issue #9576): the LVS half widens the paired names through it
    (:func:`_paired_through_same_net_as`) and the ERC half widens the
    declared supplies through it, so an undrawn tie is graded wherever it
    sits in a group that reaches a supply
    (:func:`~klayout_tools.signoff_power_delivery._erc_supply_findings`).
    A tie group holding none of ``names`` adds nothing.
    """
    closed = set(names)
    for group in set(_same_net_groups(same_net_as).values()):
        members = {name.upper() for name in group}
        if members & names:
            closed |= members
    return closed


def _paired_through_same_net_as(
    paired: set[str], same_net_as: dict[str, str]
) -> set[str]:
    """``paired`` -- the upper-cased layout aliases a report paired -- widened
    by the declared ties: a tie group holding one paired name proves every
    name in it, and a group holding none proves nothing.

    This is the alias rule item 11's LVS half applies (issue #9563). The
    cited ERC run has already graded each declared tie: one the layout does
    not draw is ``erc.expected_short_missing``, and one anywhere in a
    declared supply's tie group -- a signal-to-signal link included (issue
    #9576) -- renders ``supply_not_continuous`` before the pairing is ever
    read (``_erc_supply_findings``). So the group is one node by the spec's
    own declaration, and a row pairing any of its names is a row pairing
    the supply. A spec that declares no tie gets ``paired`` back unchanged
    -- the pre-#9563 reading.
    """
    return _closed_over_tie_groups(paired, same_net_as)


#: Issue #2025: the LVS half of T1 item 11 is not proven -- with a PDN
#: citation the same report's ``power_connectivity.status`` is not
#: ``"match"`` (``"unchecked"`` satisfies item 4, not item 11); without one
#: its ``net_correspondence`` does not pair every declared supply net to a
#: reference-side net, so the supplies were not part of the compare.
_REASON_LVS_SUPPLY_UNPROVEN = "lvs_supply_unproven"

#: Issue #11147: the cited `klt lvs` report was produced with
#: `--omit-net-correspondence`, so its ``net_correspondence`` is ``[]``
#: because the rows were *dropped*, not because the compare paired nothing.
#: Analog branch only -- the PDN branch reads ``power_connectivity``, which
#: the compaction keeps. Kept distinct from :data:`_REASON_LVS_SUPPLY_UNPROVEN`
#: because the remedy differs: cite an LVS report produced without the flag,
#: never touch the netlist.
_REASON_LVS_NET_CORRESPONDENCE_OMITTED = "lvs_net_correspondence_omitted"


def _lvs_net_correspondence_omitted(envelope: dict[str, Any]) -> bool:
    """Whether a `klt lvs` report dropped its ``net_correspondence[]`` rows
    (``net_correspondence_omitted: true``, the echo of ``klt lvs
    --omit-net-correspondence``, issue #11147) -- read off the report's own
    echo, never inferred from an empty list, which a genuinely pairing-free
    report (every ``"engine": "netgen"`` one included) also carries."""
    return envelope.get("net_correspondence_omitted") is True


def _analog_branch_reason(
    envelope: dict[str, Any], supply_spec: dict[str, Any]
) -> tuple[str | None, dict[str, Any]]:
    """T1 item 11's **analog branch** -- without a `place-and-route`
    citation (an analog block, or the doc's full-custom digital sub-case):
    ``(None, {})`` when the cited LVS report proves the reference carried the
    supply nets (:func:`_lvs_reference_carries_supplies`), otherwise the
    ``reason`` that does not and the ``detail`` qualifying it.

    A report compacted with ``klt lvs --omit-net-correspondence`` (issue
    #11147) proves nothing here: its ``net_correspondence`` is ``[]``
    because the rows were *dropped*, so reading it as "the supplies never
    paired" would render :data:`_REASON_LVS_SUPPLY_UNPROVEN` and send the
    reader to fix a netlist that is not at fault. It renders
    :data:`_REASON_LVS_NET_CORRESPONDENCE_OMITTED` instead, the report's own
    ``net_correspondence_count`` under ``detail``, so the remedy the reason
    names -- cite an uncompacted report -- is the right one. The PDN branch
    is untouched: it reads ``power_connectivity``, which the compaction keeps.
    """
    if _lvs_net_correspondence_omitted(envelope):
        return _REASON_LVS_NET_CORRESPONDENCE_OMITTED, {
            "net_correspondence_omitted": True,
            "net_correspondence_count": envelope.get("net_correspondence_count"),
        }
    if _lvs_reference_carries_supplies(
        envelope, supply_spec["supply_nets"], supply_spec["same_net_as"]
    ):
        return None, {}
    return _REASON_LVS_SUPPLY_UNPROVEN, {}


def _lvs_reference_carries_supplies(
    envelope: dict[str, Any],
    supply_nets: list[str],
    same_net_as: dict[str, str] | None = None,
) -> bool:
    """Whether an LVS report proves its **reference netlist carried the
    supply nets**, i.e. that the supplies were part of the compare rather
    than absent from it (T1 item 11's analog/full-custom branch).

    True only when ``options.power_connectivity`` was not explicitly
    disabled (``False``) *and* every declared supply appears in the report's
    own ``net_correspondence`` (``docs/cli/lvs.md``) paired to a non-``None``
    reference-side net -- itself, or through its ``nets[].same_net_as`` tie
    group (below, issue #9563). A SPICE reference satisfies both by
    construction -- it declares its own supply nets and pins, which is
    exactly why item 4's ``power_connectivity`` reports ``"unchecked"`` for
    it, and it has no reason to ever disable the option. A signal-only
    ``gate-level-verilog`` reference does not: its supplies normally exist
    on the layout side alone, so they never pair, and such a block must
    instead prove item 11 through the PDN branch (the `klt place-and-route`
    response plus ``power_connectivity``). Rejecting an explicit
    ``options.power_connectivity: false`` closes the remaining gap -- a
    gate-level-verilog reference that *does* declare explicit power ports
    could otherwise pair here even though the caller turned the power/ground
    check off, letting a block reach ``"met"`` with power delivery never
    actually verified.

    Name comparison is case-insensitive, matching how `klt lvs` itself
    matches power pin/net names (``NetlistSpiceReader`` upper-cases what it
    reads -- see ``docs/cli/lvs.md``'s ``options.power_connectivity``).

    A row's ``layout`` is `klt lvs`'s own ``expanded_name()``-derived alias
    string (``_build_net_correspondence`` in ``lvs_mismatch.py``): for a
    label-merged net -- the ordinary shape a routed supply grid extracts as,
    with per-cell rail labels, strap labels, and the promoted pin label all
    landing on one electrical net -- every alias is joined with ``|``, e.g.
    ``"G_VDDR_M1|MNT_G|VDDR|VDDR1"``. A declared supply name is proven when
    it is *any one* of a row's ``|``-split aliases, not only when it equals
    the row's full joined string -- exact-string equality would reject
    exactly the shape `klt lvs` produces for a real supply grid (issue
    #2405). This mirrors the alias-membership interpretation
    ``match_net_clusters`` already applies on the erc side of item 11
    (``erc.py``), keeping the two halves' notion of "the declared name
    matches this net" consistent -- ``match_net_clusters`` splits
    ``expanded_name()`` on KLayout's own ``,`` separator (the raw,
    un-escaped spelling ERC reads directly from ``pya``), while this
    function splits on ``|`` (the ``spice_safe_net_name``-escaped spelling
    `klt lvs` writes into its JSON envelope) -- different separators for the
    same underlying alias set, each matching the convention of the string
    it actually receives.

    **A declared supply is proven through its ``nets[].same_net_as`` tie
    too** (issue #9563). `docs/cli/erc.md` documents that key as *the* way
    to declare that a sub-block's supply port name and the assembly's name
    for it are one node, and ``same_net_as`` (``{name: the entry it is tied
    to}``, from :func:`~klayout_tools.signoff_power_delivery._erc_supply_spec`)
    lets that name be proven by the row pairing any other name of the tie
    group -- itself, the entry it is declared one net with, or a name
    further along the chain, in either direction of declaration. A row's
    ``layout`` lists only the labels its net carries, so for a top-level
    supply pin it can be the pin name alone (``{"layout": "vdda",
    "reference": "VDDA", "pin": true}``) and the alias is in no row:
    without this, the documented alias form graded ``lvs_supply_unproven``
    wherever the plainer spec that declares less graded ``met``. The ERC
    half has already graded each tie by the time this is read -- see
    :func:`_paired_through_same_net_as`. ``None``, or a spec declaring no
    tie, is the pre-#9563 reading: every declared name must pair under
    itself.

    **A compacted report proves nothing** (issue #11147): one produced with
    ``klt lvs --omit-net-correspondence`` carries ``net_correspondence:
    []`` because its rows were *dropped*, and that is ``False`` whatever
    the supplies -- never a reading of the empty list, which for no declared
    supply would otherwise pass vacuously. The caller names that case with
    its own reason (:func:`_analog_branch_reason`).
    """
    if _lvs_net_correspondence_omitted(envelope):
        return False
    if (envelope.get("options") or {}).get("power_connectivity") is False:
        return False
    paired: set[str] = set()
    for row in envelope.get("net_correspondence") or []:
        if not isinstance(row, dict):
            continue
        layout = row.get("layout")
        reference = row.get("reference")
        if isinstance(layout, str) and isinstance(reference, str) and reference:
            paired.update(alias.upper() for alias in layout.split("|") if alias)
    proven = _paired_through_same_net_as(paired, same_net_as or {})
    return all(name.upper() in proven for name in supply_nets)

"""Rule families a curated deck does not model, scoped to the geometry that
makes them applicable (issue #10032).

``coverage.unmodeled_rules`` names every official rule id a deck knowingly
leaves out, on every report. That list is deck-static: it cannot say whether
the stream in hand draws anything those rules govern, and it never changes
``status``. A sky130 stream whose only devices were thick-oxide FETs inside
``hvi`` (75/20), or MiM capacitors (``capm`` over ``met3``, ``capm2`` over
``met4``), therefore read ``clean`` while the rules that govern them sat a
few lines away in the same report.

A deck closes that by declaring each such family here together with the
geometry that makes it applicable: a ``marker`` layer that must overlap
with one of the ``over`` context layers inside a checked top cell. ``klt
drc`` records each applicable family as one ``coverage.skipped`` record, so
a zero-finding run rolls up ``clean_partial`` instead of ``clean`` (see
:mod:`klayout_tools.drc_unmodeled_families`).

A family's rules are read from the deck's live ``UNMODELED_RULES`` by id
prefix or exact id, never listed again here, so a transcribed rule leaves
its family on its own. The other thick-oxide markers (``hvtp``, ``hvtr``,
``hvntm``, ``uhvi``, ``vhvi``) keep their deck-static disclosure only:
nothing here selects them.

Kept out of ``decks/__init__.py`` and ``drc.py``, both at their file-size
ceiling (``file-size-baseline.json``), like :mod:`.unmodeled_notes`.
"""

from __future__ import annotations

from dataclasses import dataclass

from .sky130_unmodeled import UNMODELED_RULES as _SKY130_UNMODELED_RULES

#: Work-identity domain of one family's ``coverage.skipped`` record.
UNMODELED_FAMILY_WORK_DOMAIN = "drc.unmodeled_family"


@dataclass(frozen=True)
class UnmodeledFamily:
    """One geometry-scoped unmodeled rule family.

    ``id`` names the marker or rule family in the record's identity.
    ``marker`` and ``over`` are ``(layer, datatype)`` pairs: the family
    applies when the marker overlaps a drawn ``over`` layer that a
    curated rule checked. ``rules`` are the official rule ids, sorted, a
    subset of the deck's ``UNMODELED_RULES``, qualified with the native
    deck name when the same id has a different transcribed definition.
    ``description`` says what is unchecked and how to check it.
    """

    id: str
    marker: tuple[int, int]
    over: tuple[tuple[int, int], ...]
    rules: tuple[str, ...]
    description: str


def _family(
    *,
    family_id: str,
    marker: tuple[int, int],
    over: tuple[tuple[int, int], ...],
    description: str,
    prefixes: tuple[str, ...] = (),
    ids: tuple[str, ...] = (),
) -> UnmodeledFamily:
    """Select one family's ids out of sky130's ``UNMODELED_RULES``."""
    rules = tuple(
        rule
        for rule in _SKY130_UNMODELED_RULES
        if rule.startswith(prefixes) or rule in ids
    )
    return UnmodeledFamily(family_id, marker, over, rules, description)


#: Where the PDK's own checks for the families below live. `sky130A_mr.drc`
#: exposes its front-end rules behind `-rd feol=true`; `sky130A.lydrc`'s
#: `FEOL` block ships `false` with no switch. Checked 2026-12-20 against
#: open_pdks `f6eeac7d`, the deck's own pin: `sky130A_mr.drc` defines
#: `hvi.1`/`hvi.2a`, the `cap2m` family and `capm.2b`/`capm.2b_a`/`capm.5`/
#: `capm.11`; `hvdifftap.*`, `hvpoly.*`, `hv.*`, `hvnwel.9`/`hvnwell.8` and
#: `capm.6`-`capm.8`/`capm.10` and the met2/via2 definitions of
#: `capm.3`-`capm.5` are only in `sky130A.lydrc`.
_SKY130_NATIVE_DECKS = (
    "Check them with the PDK's own decks: klt drc --engine klayout --pdk "
    "sky130A --deck-var feol=true runs sky130A_mr.drc. The other listed "
    "checks and deck-qualified variants sit in sky130A.lydrc's FEOL block, "
    "which ships disabled "
    "(docs/cli/drc.md, 'Geometry-scoped unmodeled rule families')."
)

# `hvi` (75/20) selects sky130's 5 V-gate/10.5 V-drain thick-oxide domain.
# The official `difftap` union is `diff.or(tap)` (65/20, 65/44), which this
# deck checks as the `diff.width.1`/`tap.width.1` pair against the 1.8 V
# column only. The families below are the ones the deck's own
# `_HV_WELL_UNMODELED_RULES` note groups as "rules over hvi-derived
# gate/diff/nwell layers" (issue #5253) plus the `hvi` marker's own width and
# spacing rules (issue #3802).
_HVI = _family(
    family_id="hvi",
    marker=(75, 20),
    over=((65, 20), (65, 44)),
    prefixes=("hvi.", "hvdifftap.", "hvpoly.", "hv."),
    ids=("hvnwel.9", "hvnwell.8"),
    description=(
        "Diffusion or tap inside hvi (75/20) is checked against the 1.8 V "
        "column only; the thick-oxide hvi, hvdifftap, hvpoly and hv.* rules "
        f"are not transcribed by this deck. {_SKY130_NATIVE_DECKS}"
    ),
)

# `capm` (89/44) is the met3 MiM-capacitor top plate. The deck transcribes
# sky130A_mr.drc's `capm.1`/`.2a`/`.3`/`.4`/`.5` and sky130A.lydrc's
# `capm.8` (#10367); the compound checks stay unmodeled, as do
# sky130A.lydrc's distinct m2/via2 definitions of capm.3/.4/.5.
_CAPM = _family(
    family_id="capm",
    marker=(89, 44),
    over=((70, 20),),
    prefixes=("capm.",),
    description=(
        "A capm (89/44) plate lies over met3: capm.1, capm.2a, capm.3, "
        "capm.4 and capm.5 from sky130A_mr.drc and capm.8 from "
        "sky130A.lydrc are transcribed. "
        "The distinct met2/via2 variants of capm.3, capm.4 and capm.5 from "
        f"sky130A.lydrc are among the missing checks. {_SKY130_NATIVE_DECKS}"
    ),
)

# `capm2` (97/44) is the met4 MiM-capacitor top plate; its official rule-id
# prefix is `cap2m`.
_CAP2M = _family(
    family_id="cap2m",
    marker=(97, 44),
    over=((71, 20),),
    prefixes=("cap2m.",),
    description=(
        "A capm2 (97/44) plate lies over met4: cap2m.1, cap2m.2a, "
        "cap2m.3_a, cap2m.4 and cap2m.5 from sky130A_mr.drc are "
        f"transcribed. {_SKY130_NATIVE_DECKS}"
    ),
)

_FAMILIES_BY_DECK: dict[str, tuple[UnmodeledFamily, ...]] = {
    "sky130": (_HVI, _CAPM, _CAP2M),
}


def get_unmodeled_families(name: str) -> tuple[UnmodeledFamily, ...]:
    """Return ``name``'s geometry-scoped unmodeled rule families.

    A family whose every rule has since been transcribed is dropped rather
    than reported as an empty gap. A deck that declares none (and an
    unregistered name) returns an empty tuple, so one deck's families never
    leak into another's report.
    """
    return tuple(family for family in _FAMILIES_BY_DECK.get(name, ()) if family.rules)

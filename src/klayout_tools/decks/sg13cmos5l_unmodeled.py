"""sg13cmos5l curated-deck unmodeled registry: foundry rule ids the deck does
not check, reported so a ``clean`` verdict names the gap (issues #10705,
#10737).

Kept beside :mod:`.sg13cmos5l`, which re-exports it, because that module is at
its file-size ceiling; mirrors :mod:`.sg13g2_unmodeled`.
"""

#: Front-end, SalBlock and Metal1 rules defined in cmos5l's own
#: ``libs.tech/klayout/tech/drc/rule_decks/sg13cmos5l_maximal.drc`` (commit
#: ``_IHP_SG13CMOS5L_COMMIT`` in :mod:`.sg13cmos5l`) that no rule in ``DECK``
#: measures. Values are the ``drc_rules`` keys of
#: ``sg13cmos5l_tech_default.json`` where one exists:
#: - ``Act.c``: min. Activ drain/source extension, 0.23 um.
#: - ``Act.d``: min. Activ area, 0.122 um2 (issue #11846).
#: - ``Cnt.f``: min. Cont on Activ space to GatPoly, 0.11 um.
#: - ``Cnt.j``: no Cont on GatPoly over Activ.
#: - ``Gat.c``: min. GatPoly extension over Activ (end cap), 0.18 um.
#: - ``Gat.f``: no 45-degree or 90-degree angle for GatPoly on Activ.
#: - ``M1.c1``: min. Metal1 endcap enclosure of Cont, 0.05 um.
#: - ``M1.d``: min. Metal1 area, 0.09 um2.
#: - ``OffGrid.Metal1``: Metal1 vertices on the 5 nm grid (issue #11846).
#: - ``pSD.i``: min. pSD enclosure of a PFET gate not inside ThickGateOx,
#:   0.30 um.
#: - ``pSD.i1``: the same for a PFET gate inside ThickGateOx, 0.40 um.
#: - ``pSD.j``: min. pSD space to an NFET gate not inside ThickGateOx,
#:   0.30 um.
#: - ``pSD.j1``: the same for an NFET gate inside ThickGateOx, 0.40 um.
#: - ``Sal.b``: min. SalBlock space or notch, 0.42 um (issue #11846).
#:
#: Not the whole remainder: the runset defines many more ids that this deck
#: neither checks nor lists, so ``klt drc`` reports the list as partial
#: (issue #10737; the registry of decks that say so is
#: ``decks.unmodeled_notes``). Remove an id here when its rule is added.
UNMODELED_RULES: tuple[str, ...] = (
    "Act.c",
    "Act.d",
    "Cnt.f",
    "Cnt.j",
    "Gat.c",
    "Gat.f",
    "M1.c1",
    "M1.d",
    "OffGrid.Metal1",
    "pSD.i",
    "pSD.i1",
    "pSD.j",
    "pSD.j1",
    "Sal.b",
)

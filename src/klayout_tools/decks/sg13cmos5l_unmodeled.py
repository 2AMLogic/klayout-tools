"""sg13cmos5l curated-deck unmodeled registry: foundry rule ids the deck does
not check, reported so a ``clean`` verdict names the gap (issue #10705).

Kept beside :mod:`.sg13cmos5l`, which re-exports it, because that module is at
its file-size ceiling; mirrors :mod:`.sg13g2_unmodeled`.
"""

#: Front-end and Metal1 rules defined in cmos5l's own
#: ``libs.tech/klayout/tech/drc/rule_decks/sg13cmos5l_maximal.drc`` (commit
#: ``_IHP_SG13CMOS5L_COMMIT`` in :mod:`.sg13cmos5l`) that no rule in ``DECK``
#: measures. Values are the ``drc_rules`` keys of
#: ``sg13cmos5l_tech_default.json``:
#: - ``Act.c``: min. Activ drain/source extension, 0.23 um.
#: - ``Cnt.f``: min. Cont on Activ space to GatPoly, 0.11 um.
#: - ``M1.c1``: min. Metal1 endcap enclosure of Cont, 0.05 um.
#: - ``M1.d``: min. Metal1 area, 0.09 um2.
#: - ``pSD.i``: min. pSD enclosure of a PFET gate not inside ThickGateOx,
#:   0.30 um.
#: - ``pSD.j``: min. pSD space to an NFET gate not inside ThickGateOx, 0.30 um.
#:
#: Not the whole remainder: the runset defines many more ids that this deck
#: neither checks nor lists. Remove an id here when its rule is added.
UNMODELED_RULES: tuple[str, ...] = (
    "Act.c",
    "Cnt.f",
    "M1.c1",
    "M1.d",
    "pSD.i",
    "pSD.j",
)

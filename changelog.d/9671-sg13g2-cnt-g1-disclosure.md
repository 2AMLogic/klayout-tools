- **SG13G2 discloses the unchecked `Cnt.g1` pSD space to Cont on N+ Activ** (#9671, 2026-12-10).
  IHP-Open-PDK's own deck checks `Cnt.g1` (5.14, min. pSD space to Cont on
  nSD-Activ, 0.09 um), but the curated deck evaluates no rule that puts pSD
  against Cont, and `klt drc --deck sg13g2` named it nowhere, so a `clean`
  verdict could be read as covering it. A stream drawing pSD (14/0) now lists
  `Cnt.g1` under `coverage.unchecked_rules` with its threshold, next to the
  `pSD.*` and `Cnt.g2` entries; a stream without pSD does not, since the rule
  is vacuous there. The curated deck still does not evaluate it. Additive;
  `status`, `violation_count` and every checked rule are unchanged.
  `provenance.deck.content_hash` changes with the deck module, as for any deck
  edit.

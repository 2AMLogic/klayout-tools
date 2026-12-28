- **SG13G2 discloses the unchecked `Cnt.g2` pSD overlap of Cont** (#9667, 2026-12-10).
  A substrate tie with coincident pSD (14/0) and Activ and a Cont 0.08 um inside
  the Activ edge read `status: "clean"` with only the `pSD.c`/`pSD.c1`/`pSD.d`/
  `pSD.d1` disclosures, where IHP-Open-PDK's own deck also flags `Cnt.g2`
  (5.14, min. pSD overlap of Cont on pSD-Activ, 0.09 um): such a Cont clears the
  curated `activ.enclosing.cont.1` floor (0.07 um) with less than 0.09 um of pSD
  around it, and no transcribed rule puts pSD against Cont. A stream drawing pSD
  now lists `Cnt.g2` under `coverage.unchecked_rules` with its threshold; the
  curated deck still does not evaluate it. Additive; `status`, `violation_count`
  and every checked rule are unchanged. `provenance.deck.content_hash` changes
  with the deck module, as for any deck edit.

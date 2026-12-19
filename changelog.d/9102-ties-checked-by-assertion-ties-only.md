- **`klt signoff` item 11's `power_delivery.ties_checked_by_assertion` holds
  `erc.missing_tie` identities only** (#9102, a content change for some cited
  runs — **no** `schema_version` bump: no field is added, removed, renamed or
  retyped, and the key's documented meaning is unchanged; the list now holds
  what `docs/cli/signoff.md` always said it held). `klt erc` files the
  substrate-path `erc.supply_short` work under
  `erc_coverage.checked_by_assertion` too — `erc.supply_short.substrate`,
  when it rested on caller-named `ties[].isolation_boxes` or a common native
  substrate (issues #5343 and #5346) — and `klt signoff` copied that list
  verbatim. So for such a run the list of asserted *ties* carried an identity
  that is not a tie, and the text line that counts asserted ties counted it as
  one. The list now keeps the tie identities alone, in the run's own order, and
  a run whose only assertion was the substrate path prints no "asserted by the
  caller" line. Nothing is lost: the substrate path's reliance on the caller's
  coordinates is still stated in
  `power_delivery.substrate_continuity.by_assertion`, its home since #5346.
  The verdict is unchanged, every other `power_delivery` key is unchanged,
  and a run that asserted no substrate path reports byte-identical JSON.

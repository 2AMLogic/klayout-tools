- **`klt lvs` inherits the deck that extracted a pre-extracted
  `layout.netlist`** (#11045, additive — `schema_version` unchanged). A new
  request key `layout.extract_report` (pre-extracted shape only) names the
  curated-deck `klt extract` report that wrote `layout.netlist` (a runset
  engine report or a malformed deck hash is refused); once its `netlist_sha256`
  is shown to be the netlist's digest, its `provenance.deck` is recorded
  under `provenance.extraction_deck` (`{name, content_hash, report}`), beside
  an unchanged `provenance.deck`. `klt lvs --check` compares that hash under
  `provenance.extraction_deck.content_hash` and `--check --rerun` replays the
  report. An `lvs` citation's `deck_drift` in `klt signoff` reads the
  inherited deck — `current`/`stale` instead of a permanent `unverifiable` —
  and, when `layout.deck` is also recorded, takes the worse state and reports
  both entries under `deck_drift.decks`. Report-only: `status`, `reason` and
  `tier` do not change. A request, report or citation without the key is
  unchanged. See `docs/cli/lvs.md` ("`layout` shapes", "`--check` /
  `--rerun`") and `docs/cli/signoff.md` ("Deck drift in signoff citations").

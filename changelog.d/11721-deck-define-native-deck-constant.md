- **`klt drc --engine klayout --deck-define NAME=VALUE` runs a PDK-native
  deck with one of its hard-coded boolean constants overridden, and the
  sky130 curated deck's `coverage.skipped` text now says which native route
  runs which of its ids** (#11721; additive — no `schema_version` bump).
  `--deck-var` reaches only `-rd` globals, so a deck that gates its sections
  on Ruby constants was out of its reach and the flag was recorded with no
  effect: sky130A's default `sky130A.lydrc` ships `FEOL = false` and reads no
  `$feol`, so its FEOL block (`hvi.2`/`hvi.4`, `hvdifftap.*`, `hvpoly.*`,
  `hv.diff.*`/`hv.poly.*`/`hv.nwell.1`, `capm.6`–`capm.10`, ...) could run
  only from a hand-edited copy. `--deck-define FEOL=true` (repeatable; request
  field `deck_defines`) derives that copy — each named constant's lone
  `NAME = true|false` line rewritten, written to the run's scratch directory
  and launched with `klayout -r`; the installed deck is never written.
  Refused (exit 1) before anything launches unless the value is `true`/`false`,
  the deck is a single file, and it assigns the name exactly once as a lone
  boolean literal at the start of a line — `sky130A_mr.drc` sets `FEOL` in
  both branches of an `if`, so for it `--deck-var feol=true` stays the route.
  `provenance.deck` keeps the installed deck's `name` and `content_hash`
  (so `--check`, `--expect-deck-hash`, `klt deck resolve` and the batch deck
  pin are unchanged) and gains `defines`: `{source_content_hash,
  launched_content_hash, changes: [{name, from, to, line}]}`. `--engine both`
  honours it on the native side and `--engine curated` refuses it;
  `--check --rerun` replays the recorded changes, `--check` rejects the flag;
  `--list-rule-categories` lists the derived deck and records the block;
  `--print-deck-hash` prints the installed deck's hash and validates the
  override; `--backend batch` forwards `deck_defines`, and a runner too old
  for the field rejects it as unknown rather than running without it.
  Measured on the ciel sky130A install (`f6eeac7dad085`, KLayout 0.30.12):
  two `hvi` squares 0.3 µm apart give one `hvi.2` finding through
  `--deck-define FEOL=true`, none through `--deck-var feol=true`, and the
  derived deck's findings match a `--deck-file` run of a hand-edited copy.
  The curated deck's `hvi`/`capm`/`cap2m` skipped records no longer send
  every reader to `--deck-var feol=true`: the text now says that route runs
  `sky130A_mr.drc`, which declares `hvi.1`/`hvi.2a` and not the other 28
  `hvi` ids, `capm.2b`/`capm.2b_a`/`capm.11` and not the other 7 `capm` ids,
  and all four `cap2m` ids; that the rest exist only in `sky130A.lydrc`'s
  disabled FEOL block and need `--deck-define FEOL=true`; and that
  `hv.poly.6` is declared by neither deck (commented out in `sky130A.lydrc`).
  `cap2m` no longer mentions `sky130A.lydrc`. The routing is derived from a
  per-deck table held to the families' rules and, where sky130A is installed,
  to the deck sources by test.

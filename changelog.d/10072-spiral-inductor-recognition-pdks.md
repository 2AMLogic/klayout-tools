- **`klt gen spiral_inductor` recognition on sky130, gf180mcu and sg13cmos5l;
  `klt extract` recognises their windings** (#10072, third child of #10064;
  additive — **no** `schema_version` bump). `recognition_marker: true` now
  also draws the `inductor2`/`inductor3` marker, pins, labels and device text
  on sky130A, gf180mcuD and ihp-sg13cmos5l, from each deck's own
  `InductorDevice` entry, and `klt extract` cuts the winding and extracts the
  `inductor`/`inductor3` device there as it already did on sg13g2.
  sg13cmos5l's rule is its own PDK's (`ind_derivations.lvs`, the coil on
  TopMetal1 over Metal4/Metal3); sky130's and gf180mcu's are klt conventions
  on the PDK's inductor layers -- sky130's `inductor.drawing` 82/24,
  `inductor.term1` 82/26 and `inductor.label` 82/25; gf180mcu's `IND_MK`
  151/5 with klt-reserved 151/6 pins and 151/10 labels -- not characterized
  PDK devices. Recognition needs the top-metal pair of each deck and is
  refused otherwise, naming it. `device_classes` gains `inductor` and
  `inductor3` on the three decks, so `klt lvs` reads their `X` cards back and
  matches a reference with the outer ends swapped while a tap on an outer
  net is a mismatch. Unmarked metal is untouched. The additional rule sources
  change `provenance.deck.content_hash` for sky130, gf180mcu and sg13cmos5l.
  Reports pinned to the previous hashes become stale after upgrading.
  `klt drc --check` exits 3, `klt lvs --expect-deck-hash` rejects the previous
  hash, and signoff reports `deck_drift` as `stale`. On sg13cmos5l, shapes on
  `TEXT.drawing` (63/0) move from `ignored_layers` to
  `device_recognition_only_layers` in extraction reports. On sg13g2, the
  `drc_hints.notes` text for `recognition_marker: true` now identifies the
  marker and pin layers by layer/datatype (27/0 and 27/2) instead of their
  `IND` and `IND.pin` names. See
  [`docs/cli/gen.md`](docs/cli/gen.md) and
  [`docs/cli/extract.md`](docs/cli/extract.md) "Spiral inductor devices".

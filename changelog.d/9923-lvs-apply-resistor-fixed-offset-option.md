- **`klt lvs`: `options.apply_resistor_fixed_offset` (default `true`) switches the layout deck's resistor `fixed_offset_ohm` correction off without giving up the deck's device-class recovery, and a deckless pre-extracted `layout.netlist` whose `X` cards a curated deck would recover now reports a `device.deck_missing` warning** (#9923).
  Since #1157 a bulk-bearing drawn resistor is an `X` card that only `layout.deck`
  reads back as a resistor device, and that same field switches the #585 correction
  on -- so a default-extracted series chain (one head term already in each written
  `r`) could recover its devices or compare `R` as written, never both: with
  `layout.deck` and `options.combine_devices` the correction applied the deck's width
  factor to the folded sum and then added a head term. Without a deck the
  cards were read as abstract circuits. With `"apply_resistor_fixed_offset": false` the written `r` values are compared as
  they stand: on a three-primitive `res_high_po` chain written in the writer's
  `X`-card shape, a reference stating the chained resistance goes `mismatch` on
  `r` (chained value plus one head term) to `match` with `R` compared.
  `layout.file` honours the
  option the same way (extraction leaves the head term out; nothing adds it back).
  Default behaviour is unchanged, and `device.series_fold_offset_absorbed` now
  says which value each extraction pairing produces instead of asserting the
  deferred pairing's `(N-1)` arithmetic for every run; it is not emitted when the
  correction was switched off. The option is echoed under `options` only when
  `false`, and `--check --rerun` replays it. A bare `{"netlist", "top"}` request
  whose `X` cards name a curated deck's resistor, inductor or MoM-capacitor class
  now carries one `device.deck_missing` warning naming the missing `layout.deck`.
  The warning includes cards in active SPICE includes and library sections and
  identifies each card's enclosing circuit in `details.occurrences`. Includes
  are followed as the reader opens them (relative, `~/` and local `file:`
  URIs, and inline `data:` sources), an inductor card is reported whatever its
  parameters, and a card is reported only when the deck would recover it: the
  reader ends a card at `;` but not at `$`. When a card states a parameter
  value the deck's reader cannot use (`r={value}`), the warning says to write a
  number before adding the deck, which would otherwise fail the read. The #3078
  refusal for a `reference.deck`-only request still comes first.

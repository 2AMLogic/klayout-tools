- **`klt extract --deck sg13g2` extracts the centre-tapped spiral inductor as a
  four-terminal `inductor3` device** (#10071; additive — **no** `schema_version`
  bump): an IHP `inductor3` winding (marker 27/0, `inductor3*` text, `LA`/`LB`
  pins on TopMetal1 and an `LC` tap pin on TopMetal2, per the pinned PDK's
  `ind_derivations.lvs`) was rejected as "a different inductor family", which
  left its three terminals merged through the winding. It now extracts as
  `devices[].class` `inductor3` with terminals `a`/`b`/`c`/`sub` — `A`/`B`
  equivalent, the tap `C` a terminal of its own — and writes
  `XD_$n a b c vsubs inductor3`; `device_classes` gains `inductor3`. `klt lvs`
  reads that card back given a deck (in the reference, in a pre-extracted
  layout, and in the deckless `device.deck_missing` guidance and bare-card
  request error), so a reference that swaps the outer ends matches while one
  that moves the tap onto an outer net is a mismatch (anchor the top-level
  pins on a one-device layout). A malformed marker is reported once, by the
  rule whose family its label names, and a layout mixing `inductor2` and
  `inductor3` earns no diagnostic. The two-terminal `inductor` is unchanged.
  See [`docs/cli/extract.md`](docs/cli/extract.md) "Spiral inductor devices".

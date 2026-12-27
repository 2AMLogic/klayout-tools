- **`klt extract --parasitics` and `klt pex` select a sky130 interconnect
  corner with `--deck-option parasitic_corner=<hrhc|hrlc|lrhc|lrlc>`**
  (issue #11273). The sky130 deck offered nominal interconnect coefficients
  only, so a post-layout timing check or re-simulation could not include a
  high-R or high-C (or low) interconnect leg on the first-target PDK. The
  four styles are the corner blocks of the same public `sky130A.tech` the
  nominal table is transcribed from, at the same pinned open-pdks commit, and
  are applied the way GF180MCU's are (#8134): poly and metal sheet
  resistance, the poly and inter-metal cuts, ground area and fringe
  capacitance, adjacent-metal overlap and metal sidewall coupling. The rows
  are transcribed as published, including the high-capacitance met2/met1
  overlap (313.0 aF/um^2, against 133.86 nominal and 80.4 low). Coefficients
  the nominal deck does not model (diffusion contacts, non-adjacent overlaps,
  poly sidewall) are not added. `provenance.deck.options.parasitic_corner` and
  its `options_explicit` entry record the choice, and `klt pex --dry-run`
  accepts and echoes it. Omitting the option and selecting `nominal` produce
  identical SPICE netlists and `parasitics` report blocks. Explicit
  cut-resistance overrides and per-net MoM values keep precedence. An unknown
  value on sky130 is refused with the list
  `nominal, hrhc, hrlc, lrhc, lrlc`; decks without corner styles still accept
  `nominal` only, and GF180MCU behaviour is unchanged. Internal: the shared
  corner application moves from the GF180MCU module to
  `decks.parasitics.corner_deck`, and sky130's `PARASITICS` table moves to
  `decks/sky130_parasitics.py` (still `decks.sky130.PARASITICS`), the split
  GF180MCU and SG13G2 already use, because `decks/sky130.py` sits at its
  file-size ratchet; like theirs, that table now sits outside the sky130
  DRC `content_hash` pin. No JSON field is added or renamed.

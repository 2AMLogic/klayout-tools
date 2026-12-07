- **`klt place-and-route` retracts a free wire tip that keeps a placed ASAP7 V1
  landing in paired `V1.M1.EN.1` / `M1.S.4` violation** (#9335). Under v0.10.0
  an 18 × 18 nm `VIA_VIA12` cut whose 22 nm cut-flush landing face looked at
  an 18 nm wire end across a 22 nm gap stayed a deck marker for both rules:
  the enclosure repair's local spacing check refused every addition while
  the tip pair sat in its window, and the tip repair refused the pair
  because the face alone only trades `M1.S.4` for `M1.S.2` and the end could
  not widen into occupied tracks. Once the two add-only repairs settle, a
  new pass cuts back the short end of a top-level wire facing such a landing
  by the smallest amount that clears the local M1 spacing (from the deck's
  own threshold, in 1 nm steps, at most 36 nm further), and the enclosure
  repair then extends the landing. The cut is made only when the removed
  strip is a dangling tip -- entirely within that one conductor, meeting no
  V0/V1 cut, passive marker, M1 label, library-cell M1 or other conductor,
  and leaving one polygon above the deck's 504 nm² minimum area -- so no net
  changes; the wire keeps its net property. Wire sides, via metal,
  library-cell wires, tips carrying a connection and bare pads are never
  touched. `via_pad_trim` gains the additive counter
  `m1_landing_wire_tips_retracted`; no existing field changes meaning and
  there is no `schema_version` bump. The committed fixture is the measured
  case: the packaged deck reports exactly the two markers before and nothing
  after, in every placement orientation.

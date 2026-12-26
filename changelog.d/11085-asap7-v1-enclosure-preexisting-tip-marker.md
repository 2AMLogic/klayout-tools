- **`klt place-and-route` no longer leaves a placed ASAP7 V1 landing in
  `V1.M1.EN.1` when the only thing blocking its legal enclosure addition is an
  M1 tip marker that no merge-time pass can change** (#11085). The enclosure
  repair's local spacing check is "no local M1 violation", so an `M1.S.2`
  pair between two pins of one shipped master, or one between a landing pad's
  edge and a master pin's edge, refused every `V1.M1.EN.1` addition in its
  75 nm window; neither add-only repair takes such a pair and no wire tip
  faces the landing, so the landing stayed in `m1_v1_enclosures_remaining` on
  every iteration. The strict check stays, because it is what gives the
  wire-tip retraction of #9335 its turn. Only once the landing-pair repair,
  the strict enclosure repair and the tip pass all change nothing does the
  enclosure repair run again with a check that refuses only the `M1.W.1` or
  `M1.S.1`–`S.6` pair an addition creates or changes, and the loop then
  rechecks the strict repairs. The conductor and protected-site guards are
  unchanged, the landing-pair and wire-tip repairs keep the strict check, and
  no report field changes meaning: such a repair counts in
  `m1_v1_enclosures_repaired` and the marker stays in `tip_check`. On the
  committed reproduction, at the deck's own dbu, the trim now reports 1
  enclosure repaired and 0 remaining where it reported 0 and 1, and the
  packaged deck drops `V1.M1.EN.1` and keeps exactly the `M1.S.2` it had.

- **ASAP7: the DEF-to-GDS merge fills the notch between a via landing and its
  own pin** (#12600). A `VIA12` pad overhanging a pin's arm, as on `AO21x2`,
  could face another edge of the same pin across a notch and violate `M1.S.5`
  while the router reported no violations. The merge now fills that gap with
  M1 where both edges bound one conductor and the addition is safe, and
  reports the count in the new `via_pad_trim.m1_landing_notches_filled` field.
  The same fill applies to same-conductor `M1.S.2` and `M1.S.4` notches,
  including the `AOI21xp33` shape recorded under #11090.

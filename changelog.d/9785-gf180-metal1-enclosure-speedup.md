- **`klt drc` checks `enclosing` rules in a fraction of the time when few cuts
  sit near a conductor edge** (#9785). The curated engine now runs the
  facing-edge check only on the cuts within reach of a conductor edge and the
  conductor polygons near them, instead of on every cut. A cheap sampled probe
  decides first: if more than 10 % of the cuts are within reach of an edge (a
  layout drawn at the deck's own minimum enclosure), or there are too few cuts
  to sample, the plain check runs as before, so a dense layout is never made
  several times slower. Either way the reported edge pairs and violation
  geometry are unchanged. On the 2.5 M-contact `blocks/gf180-efuse-otp`
  `die_top`, `metal1.enclosing.contact.1` and `metal1.enclosing.via1.1` went
  from 350 s and 331 s to 14 s and 6 s.

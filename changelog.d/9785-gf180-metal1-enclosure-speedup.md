- **`klt drc` checks `enclosing` rules in a fraction of the time on dense routed layouts** (#9785).
  The curated engine now runs the facing-edge check only on the cuts within
  reach of a conductor edge and the conductor polygons near them, instead of on
  every cut. The reported edge pairs and violation geometry are unchanged. On
  the 2.5 M-contact `blocks/gf180-efuse-otp` `die_top`, the batch runner's full
  `gf180mcu` deck went from 2850 s to 1493 s, with `metal1.enclosing.contact.1`
  and `metal1.enclosing.via1.1` going from 350 s and 331 s to 14 s and 6 s.

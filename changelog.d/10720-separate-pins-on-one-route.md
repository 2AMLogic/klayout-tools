- **`klt pex --resistance-network` writes one `.SUBCKT` pin per label position
  on a net, with the route resistance between them** (#10720). A wire labelled
  `PAD` at one end and `AIN` at the other was one pin, `AIN|PAD`, so a
  testbench read 0 ohm across it. This also covers a wire with no device on it,
  and replaces the 1 µΩ tie of `--tie-declared-pins` between such pins. The
  extracted `.SUBCKT` of a net with several labels therefore gains pins in this
  mode; use `--pins` to choose them. Labels that cannot be separate pins (the
  same name twice, names differing only in letter case, one shared position, a
  label on an exactly square pad) stay joined, and the new `network.pin_labels` report says why. Other modes
  are unchanged.

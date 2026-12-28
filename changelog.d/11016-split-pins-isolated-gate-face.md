- **`klt pex --resistance-network` writes a gate net with two pin labels as
  separate pins when a gate face sits on poly past the channel** (#11016).
  That face reaches no other port (issue #10576), and the path that gives
  each label a pin of its own did not leave it out, so the labels stayed on
  one joined pin (`GA|GB`) with `pin_labels.reason`
  `pair_resistance_unavailable`, although the same net with one label was
  written `reduced`. The face is now left out on that path too: the labels
  become pins with the solved poly route between them and
  `pin_labels.separate_pins` is `true`. A `pin:` port that reaches no other
  port, and any other disconnected group, still refuses the split, and the
  net keeps its joined pin. No JSON field changes name or type.

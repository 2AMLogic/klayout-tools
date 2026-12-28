- refactor(gen): share one plain-layer rule lookup between the ring strap
  window and the compose layer rules (#9003). `gen_ring_ports` and
  `gen_compose_layer_rules` each carried a private copy of
  `_min_rule_um_for_layer`; both now call `gen_plain_rules.min_rule_um_for_layer`.
  Reported `ports[]` and compose geometry are unchanged. The ring window
  keeps insetting by the deck rule `klt drc` judges a strap with, and its
  docstring no longer claims to be the exact lookup `compose()` runs, which
  also applies GF180 top-metal via-landing floors the ring never draws on.

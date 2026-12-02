- **`klt extract`'s n-well binding marker docstring states the real rule**
  (issue #8369, 2026-12-02): the `NWELL_BODY_BINDING_MARKER` comment in
  `extract_abstract.py` said a header line is written only for a pin whose
  every access point was a LEF n-well box, and that a pin resolved from an
  in-cell label "gets no line" — but the #8319 code (and
  `docs/cli/extract.md`) marks a `well_label` text point too, whenever every
  instance's winning probe hit the restored `nwell` conductor; a
  `well_label` point that missed the well and reached metal only through the
  cross-layer fallback was already unbound and unmarked (the suspected false
  checked match was refuted by measurement). The docstring now says exactly
  that, and a parameterized regression test pins it: a `64/5` `VPB` text
  parked off the well over parent met1 named `DECOY` or `VPWR` emits no
  marker, keeps `VPB` out of `nwell_body_pins`, and leaves it in `klt lvs`'s
  `unchecked_expected_pins` with `well_pin_method` `null`. Docs and tests
  only; no behaviour change.

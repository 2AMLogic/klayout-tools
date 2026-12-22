- **`klt gen mos_array`/`diff_pair`: migration note for `TAP_PAD<k>` ports
  and custom routing clients** (#10315). Ring-less gf180mcu body-tap pads
  and their `TAP_PAD<k>` ports first shipped together in `v0.8.0`. Clients
  could infer these pads from Metal1 components with no reported port only
  on output from pre-release builds between #3648 and #4143. The reporting
  change (#4143) left the pad geometry unchanged. Once the ports appear,
  the inference drops the pads from the obstacle set, so a route across a
  pad can short its signal to the substrate/well rail. Use the `TAP_PAD<k>`
  entries directly (centre `x_um`/`y_um`, side `width_um`), or exclude the
  `TAP_PAD` prefix from the ports that claim a component. See "Migration:
  `TAP_PAD<k>` and custom routing clients" in `docs/cli/gen.md`.

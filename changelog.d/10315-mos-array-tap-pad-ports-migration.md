- **`klt gen mos_array`/`diff_pair`: migration note for `TAP_PAD<k>` ports
  and custom routing clients** (#10315). Since `v0.8.0` (#4143) a ring-less
  gf180mcu array reports each body-tap pad it draws as a `TAP_PAD<k>` port.
  A client that inferred the taps from "Metal1 components with no reported
  port" silently drops them from its obstacle set, and a route across a pad
  ties its signal net onto the substrate/well rail (`klt extract` reports
  `merged_net_labels` such as `GND_DRV|x2_n4|x3_lockout`). No generator
  geometry changed. Use the `TAP_PAD<k>` entries directly (centre
  `x_um`/`y_um`, side `width_um`), or exclude the `TAP_PAD` prefix from the
  ports that claim a component. See "Migration: `TAP_PAD<k>` and custom
  routing clients" in `docs/cli/gen.md`.

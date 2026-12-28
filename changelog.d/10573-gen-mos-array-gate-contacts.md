- **`klt gen mos_array`: `gate_contacts` contacts a folded unit's gate comb at
  every finger** (#10573). With `finger_topology: "parallel"`, `fingers` > 1
  and `gate_contact: true`, the default `"single"` keeps the original cell:
  one contact at the comb's centre, so an outer finger's gate current runs
  the whole comb. `"per_finger"` puts one contact on the comb above every
  finger, all enclosed by one continuous local-metal strap. On the issue's
  16-finger GF180 unit `klt extract --resistance-graph` reports 295 ohm
  between the two outermost gate faces with `"single"` and 86 ohm with
  `"per_finger"`. The unit's extent, its pitches and its `U<i>_G` port are
  identical in both modes, and it still extracts as one folded device.
  `"per_finger"` without a contacted parallel comb, or an unknown mode, is
  rejected naming the accepted modes and the required settings. Omitting the
  option reproduces the previous output byte for byte. See
  `docs/cli/gen.md`.

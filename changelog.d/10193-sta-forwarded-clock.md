- **`klt sta` times a block's outputs against the clock it forwards** (#10193). A
  `constraints.generated_clocks` entry may target a top-level `port` instead of a linked
  `pin`, `divide_by` may be `1` for a same-frequency forwarded clock, and an entry may
  name its clock with `name` instead of the indexed `klt_gen_clk_<i>` default. The
  `clock` of an `input_delays` / `output_delays` entry may name a generated clock by
  that name or indexed default, so the insertion delay between a block's clock input
  and its forwarded clock output is inside the setup and hold checks. A port that
  carries a generated clock is no longer counted in
  `constraint_completeness.unconstrained_endpoints`: it is removed before the count and
  listed in that record's new `clock_ports`, while an ordinary output left without a
  delay stays counted. `klt place-and-route`, whose generated clocks are CTS roots at
  linked pins, rejects the `port` target with a request error and otherwise accepts the
  same entries.

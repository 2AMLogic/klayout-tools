- **`klt sta` reports propagated-clock evidence for every declared clock**
  (#10480). A def-mode request with several `constraints.clocks` and
  `propagated_clock: true` already propagated every clock, but
  `clock_propagation` described only the first one listed and did not say
  which. The block now carries `clock`, the name of the clock its
  `clock_sinks`, `max_network_latency_ns` and `clock_sinks_sample` describe
  (still the primary clock, with the values they had), and `by_clock`, the
  same three fields for each port clock keyed by clock name, from one
  sink-count query per clock. Listing the clocks in another order changes
  `clock` and the three top-level fields and leaves every `by_clock` entry as
  it was; a clock that reaches no register clock pin reports `clock_sinks: 0`
  under its own key, and a clock whose count query failed reports `null` for
  that clock alone. Text output prints one `clock_propagation[<clock>]` line
  per clock when there is more than one. A single-clock request generates the
  previous Tcl byte for byte and gains only `clock` and a one-entry
  `by_clock`; generated and virtual clocks are not listed. One limit measured
  on OpenROAD `26Q3-1510-g6cb3f2b704`: with the scalar `input_delay_ns`, which
  also lands on secondary clock ports, the engine's latency report names the
  secondary clock's sink pins under the primary clock too, so the primary
  clock's latency and sample (top level and `by_clock`) can include them; the
  sink counts are unaffected. That behaviour is older than this change and is
  tracked as #10494.

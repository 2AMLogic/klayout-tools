- **`klt extract --parasitics-net probe:<name>` / `--critical-net probe:<name>`
  select the net a `--probe` of that name found, on the same extraction**
  (#10207).
  An unlabelled net's only name is the `\$N` placeholder the extractor
  assigns, which is unknown until an extraction has run, so scoping a parasitic
  pass to one took two extractions and a hand-written join. The probe rows are
  now evaluated before `parasitics_compute` and reused for `probes[]`; the
  probed net is resolved through its `cluster_id` to the selector spelling and
  joins the exact names and pattern matches, so the ground R/C pass, the
  lateral coupling pass and `--distributed-rc` treat it exactly as if named.
  `parasitics.parasitics_net_probes` / `critical_net_probes` report
  `{<probe name>: {"net", "net_id"}}` under the existing `schema_version`.
  A selector naming no probe, finding no net, or landing on a net the passes
  never select raises an error before parasitics are computed.
  **Breaking for existing exact names beginning with `probe:` or `literal:`.**
  Both prefixes are now selector syntax in `--parasitics-net`, `--critical-net`,
  and the request document fields `parasitics_nets` and `critical_nets`. To
  select nets labelled `probe:clk` and `literal:foo`, use `literal:probe:clk`
  and `literal:literal:foo`, respectively. A bare `literal:foo` now targets
  `foo`, and reports echo resolved names without the escape. Both prefixes
  remain ordinary glob text in the pattern flags.

- **`klt extract --parasitics-net probe:<name>` / `--critical-net probe:<name>`
  select the net a `--probe` of that name found, on the same extraction**
  (#10207; `klt extract` `schema_version` unchanged, additive fields only).
  An unlabelled net's only name is the `\$N` placeholder the extractor
  assigns, which is unknown until an extraction has run, so scoping a parasitic
  pass to one took two extractions and a hand-written join. The probe rows are
  now evaluated before `parasitics_compute` and reused for `probes[]`; the
  probed net is resolved through its `cluster_id` to the selector spelling and
  joins the exact names and pattern matches, so the ground R/C pass, the
  lateral coupling pass and `--distributed-rc` treat it exactly as if named.
  `parasitics.parasitics_net_probes` / `critical_net_probes` report
  `{<probe name>: {"net", "net_id"}}`. A selector naming no probe, finding no
  net, or landing on a net the passes never select is an error raised before
  any parasitics is computed. `literal:` escapes a net literally named
  `probe:...`; `--critical-net-pattern`/`--parasitics-net-pattern` keep
  treating `probe:` as an ordinary glob.

- **`klt sim` deck-list batch jobs now get the runner-side request-feature
  gate and the report-level feature diagnostic the corner job already had**
  (issue #9032, additive — `klt sim` `schema_version` unchanged): the deck
  job command omitted `required_features`, so a deck job submitted while the
  published image identity is unknown ran on whatever image booted, and a
  registry feature that image predates was reported only after the run. The
  job command now carries the same feature gate as a corner job (a deck list
  using no registry feature builds the command it built before), and the
  pre-launch `warn` finding the deck path dropped — like the post-run entry
  the job's identity file records — is lifted into a new top-level
  `diagnostics[]` on the deck report, as a corner report lifts it. The key is
  present only when an entry was lifted, on a blocking run, a split run (the
  merged report keeps the first slice's entry) and `--attach`; a deck-list
  `--submit-only` payload carries the pre-launch entry the same way. See
  `docs/cli/sim.md`, "Request-feature capability check".

- **`klt sim --attach <shard map>` collects a gated, unpinned split run once
  the host's PDK stamp is corrected, and an `--attach` refusal no longer says
  `--resume` or advises deleting the map** (#10900). Under
  `options.require_pdk_match` without a `models.pdk_expect` pin the gate keys
  the submitting host's own PDK stamp into the resume fingerprint, and a
  corner request's shard map is written with that fingerprint. So after a
  first attach had withheld every corner (`pdk_stamp_mismatch`: the host's
  stamp was not the workers'), correcting the host's PDK changed the
  fingerprint and the repeated `--attach <shard map>` was refused with
  `resume_fingerprint_mismatch` before anything was collected -- worded
  "`--resume`: ... delete it or drop `--resume`", which would have discarded
  the route to the shard jobs already paid for. A gated, unpinned run's shard
  map now records the PDK requirement it was keyed with (`pdk_requirement`),
  and `--attach` of a gated, unpinned request tolerates exactly the host's
  stamp having changed: every shard is collected
  and graded against the attaching host's current stamp, nothing is launched,
  a line on stderr says what happened, and the map keeps the fingerprint and
  the requirement it was written with. Older maps still require an exact
  fingerprint match. Changes to another fingerprint input, such as the netlist,
  Monte Carlo seed, PDK variant or model staging option, still cause a refusal. Every
  `--attach` refusal now keeps the map, lists each shard's job id for a
  per-shard `--attach <job id>`, and names the PDK requirement as the cause
  when the request shows it changed (as a possible cause when the map does
  not record it); it never says `--resume` or asks for the map to be deleted.
  A pinned request behaves as before and the gate still fails a run whose
  worker stamp does not match. A retry never records a requirement for jobs
  that were submitted with a pin. A repeated sharded `--submit-only` into an
  occupied directory is now also refused when the request differs outside its
  `batch` fields, also where the fingerprint does not show it (a dropped pin,
  for one), rather than recording the new request over the old jobs. The
  `--resume` refusals are unchanged. See `docs/cli/sim.md`, "Requiring a PDK
  revision match" and the shard-map notes under `--submit-only`.

- **`klt place-and-route --backend batch` can submit a route and collect it
  from a later session** (#9761): a single-unit batch run moved the route off
  the host, but the submitting `klt` polled until the job ended (hours for a
  large block), so a session that ended first never collected the runner's
  `.klt/place-and-route/`. `--submit-only` now uploads and launches the same
  job, writes `.klt/place-and-route/par-submit.json` and exits `0` with a
  `status: "submitted"` payload (`job_id`, `bucket`, `region`, `jobs_prefix`,
  `job_uri`, `launched_at`, `request_sha256`, `manifest_path`, `target_stage`),
  without polling. `--job-status JOB_ID` reads one job state (the `klt sim
  --job-status` payload). `--attach MANIFEST` waits for the job, installs its
  artifacts and emits the report a blocking run emits. The three flags are
  new, and a run without them is unchanged. `--attach` refuses a request whose
  flow-defining fields differ from the submitted one (`par_manifest_mismatch`;
  `batch` and `threads` may differ) and a manifest that is unreadable or
  malformed (`par_manifest_invalid`). Refused before anything is uploaded,
  with `par_async_unsupported`: a multi-corner `pdk.rebuild_corners`,
  `--resume`, `request.outputs.dir`, and a run that resolves to the local
  backend. A host-default `$KLT_SIM_BACKEND=batch` keeps a single unit local,
  so `--submit-only` needs `--backend batch`. `--wait-for-capacity` applies to
  `--submit-only`'s launch. Not covered: a checkpoint inside the route stage,
  an upload root wider than the request directory, and an asynchronous
  multi-corner request. See `docs/cli/place-and-route.md`, "Submit now,
  collect later".

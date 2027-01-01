- **`klt sim` corner reports can name the job that ran them** (#12426). Set
  `KLT_SIM_RUN_CONTEXT='{"job_id":"ci-12426","attempt":"002"}'` in the job's
  environment and every corner report it produces -- JSON stdout, the
  `--report-out` copy, on `local`, `local-parallel` and from the client of a
  `batch` run -- carries that object verbatim as `environment.run_context`
  (`"002"` stays `"002"`). Unset or blank, no field is written and the report
  is unchanged; `environment.request_identity`, the corner ids, the
  measurements and the verdicts are the same with any label or none. The
  label is unauthenticated: confirm it against the scheduler's records before
  attributing a report to a job. It is never merged into `environment`, so a
  `job_id` inside it cannot populate `corners[].job_id` or `environment.remote`
  and a `backend`/`engine_host` key overrides nothing. A value that is not a
  flat JSON object (strings, finite numbers, booleans, `null`; at most 4096
  characters) is refused with the usual error envelope before any corner is
  dispatched. Deck-list and command-list reports carry none.

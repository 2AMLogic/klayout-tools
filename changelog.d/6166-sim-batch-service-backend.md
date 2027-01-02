- **`klt sim --backend batch-service` runs a batch job through the fleet's
  launch service, with no cloud credential on the submitting host**
  (2AMLogic/2am#6166). The job and its report are the ones `batch` produces;
  the submit, staging and collection go through the service and the presigned
  URLs it relays, so no `aws` command and no launch script is run. The request
  names a repository (`--repo`, `$LOOM_REPO` or the `origin` remote) and an
  issue (`--issue` or `$LOOM_ISSUE`, required), and the most the run can cost
  is printed before it is submitted (`--estimate-only` stops there). A spent
  monthly budget is the terminal `error.code: "batch_budget_exceeded"`; a
  failed repository binding is `batch_binding_no_live_dispatch` or
  `batch_binding_issue_not_found`. Settings are `$KLT_BATCH_SERVICE_URL` and
  `$KLT_BATCH_SERVICE_KEY_FILE`. `batch` is unchanged. Deck-list and
  command-list requests, `--resume`, `--attach` and `--submit-only` are not
  served by the new backend yet. As a `$KLT_SIM_BACKEND` host default it
  keeps one-unit runs and one-entry deck or command lists on the host, and
  `klt place-and-route` runs on the host under it. See docs/cli/sim.md
  "Batch service backend". On every backend, `klt sim
  --regrade` now applies `--max-workers`, `--max-units-per-job` and
  `--max-concurrent-jobs` to its re-run and refuses (exit `2`) any flag it
  would have ignored, `--cancel` among them.

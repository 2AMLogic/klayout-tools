- **`klt sim --backend batch` no longer installs the worker's own
  `report.json` with kept artifacts** (#11407, a file that is no longer
  written — no report field changes). The corner job runs `klt sim --backend
  local-parallel --outdir "$EDA_OUTPUT_DIR/artifacts"`, so the job instance
  also writes its own `artifacts/report.json`, and `options.keep_artifacts`
  copied it home beside the decks and logs. It stayed at
  `<outdir>/report.json` whenever the client's own `batch` report did not
  overwrite it: a `--batch-set` member whose `run` raised or that the
  scheduler abandoned (`report: null`, `expected_report`), and a
  single-request run whose `--report-out` named another file. A consumer
  reading it saw `local-parallel`, `engine_host: local`, no
  `environment.remote` and the runner's `klt_version` for units that ran on
  the fleet. The installer now leaves the collected tree's top-level
  `report.json` behind on every path (a sharded member's per-job directory
  included); per-corner artifacts are installed and their paths localised as
  before, and a client report already at that path is left alone.

- **A `klt drc --backend batch` run stopped on a batch image whose klt
  predates the per-rule checkpoint (older than 0.10.3) now says why no
  partial artifact exists** (#9786; additive). The runner writes the
  checkpoint, and the runner-version gate compares major.minor only, so a
  0.10.x client on the 0.10.0 image got the plain timeout and looked broken.
  The error keeps its code and exit, appends `no partial results: the batch
  runner (klt <version>) predates the per-rule checkpoint (klt 0.10.3);
  update the runner image` and carries the same text in
  `error.partial_report_error`. Two live stops on 2026-12-21 also showed the
  fleet harness files the runner's exit 124 under its own `timeout` state, so
  a stopped run reports `batch_job_timeout` whichever timer ended it; the
  docs and the batch tests' fake harness now say and model that.

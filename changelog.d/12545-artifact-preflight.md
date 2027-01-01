- **`klt artifact preflight` checks, before a long run, that the broker will
  take a put** (#12545). `put` met a broker refusal only once it had a file to
  hash, so a harness learned of `403 repo_unknown` after the run that produced
  its 500 objects, for a repo that `put` had inferred from a local `origin`
  path. `klt artifact preflight [--repo OWNER/NAME] [--broker URL]` takes no
  file and no manifest. It resolves the repo and the broker as `put` does and
  sends the broker `put`'s own request for a fixed probe digest, so a broker
  that lets the caller read but not put fails it. Nothing is uploaded, no
  object is created and no manifest is written; a presigned URL in the answer
  is discarded unused and never printed. Exit `0` and `status: "accepted"`
  need an answer a real upload could use; a refusal, a missing or invalid
  broker or repo, an unreachable broker and an unusable answer exit `1`. The
  output names the repo and what named it (`repo`, and `repo_source`: `flag`,
  `env` or `origin`) on acceptance and, once the repo is known, on every
  failure, where a refusal keeps `error.code: "broker_refused"` with
  `broker_status`, `broker_error` and `broker_message`. It confirms the
  broker's answer at that moment only: the `put` after the run can still be
  refused or fail. Reports and errors identify a test store even when it is
  unreachable. Both `preflight` and `put` reject malformed presigned headers
  with `broker_bad_response` before any transfer.

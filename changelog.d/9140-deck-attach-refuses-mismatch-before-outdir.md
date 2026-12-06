- **`klt sim --attach <job id>` on a deck list refuses a job that ran other
  decks before touching the outdir** (issue #9140): the request check ran
  only after collection, and collecting installs unit trees under `-o` -- it
  removes each of the request's unit directories and copies back the ones
  the job produced. Attaching one shard of a split deck list by its job id
  with the whole request therefore deleted the other shards' collected unit
  directories before failing with `attach_request_mismatch`. `klt` now reads
  the request the job was submitted with (`inputs/request.json` under the
  job's prefix) and refuses a mismatch before the job is polled, so nothing
  under `-o` is collected, removed or written. If the submitted request
  matches, `klt` also checks the downloaded report's deck IDs before
  installing its unit trees, including when it recovers a failed job. A job
  whose submitted request cannot be read, or is not a deck-list request, is
  refused the same way (`batch backend failed: …`), before the outdir is
  touched. A matching attach is unchanged, and `--attach <batch-shards.json>`
  re-collects a `collected` shard whose unit directories are gone from `-o`.
  See `docs/cli/sim.md`, "Waiting, job id, and re-attaching".

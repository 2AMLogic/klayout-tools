- **`klt place-and-route --attach` can collect a `--submit-only` job from
  another checkout or host** (#12597): `--attach` took only the
  `par-submit.json` manifest, which is written under the submitting checkout's
  `.klt/place-and-route/` and is neither uploaded nor committed, so a later
  session elsewhere could read the job with `--job-status` but not collect it.
  `--attach JOB_ID --request-sha256 DIGEST` now collects it with the two
  values the submit printed. The request must hash to the submit-time digest
  (`par_manifest_mismatch` otherwise, before the fleet is read; `batch` and
  `threads` may differ). The bucket, region and jobs prefix resolve as for
  `--job-status`. The image profile and job timeout are read from the job's
  own `job.json`, so the report names the profile the job ran on and a
  request that names another one is refused. Every single-unit
  submit now records its `request_sha256` with the job
  (`inputs/submit_identity.json`), so a job id paired with another submit's
  digest is refused, even when the two differ only in a macro file. A job
  submitted before this is matched on its uploaded request, and refused where
  the upload's rewrite of macro paths leaves that undecided. An id the bucket
  does not hold fails at once with `batch_unknown_job`. Liberty deck hashes are
  resolved on the collecting host, as for a blocking run. An image published
  since the submit does not stop collection by id. A `request.batch` that is
  not an object is now an error from every batch form instead of a traceback.
  The text output of `--submit-only` now prints
  `request_sha256` and the by-id collect command. `--attach MANIFEST` is
  unchanged. See `docs/cli/place-and-route.md`, "Collecting without the
  manifest".

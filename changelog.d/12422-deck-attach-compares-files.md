- **`klt sim --attach` on a deck list refuses a job that ran other files than
  the local ones** (#12422). The attach compared deck ids only. A deck file,
  declared input or staged include edited after the submit was collected as
  the old job's result, `status: "pass"` included, with no diagnostic. Before
  polling, `klt` now compares the SHA-256 of each of those files with the file
  the job was submitted with, and refuses a difference with `error.code:
  "attach_request_mismatch"`. The message names every differing deck, its
  files and its job, and says how to recover (restore the submitted files, or
  submit the edited decks as a new job). Nothing under `-o` changes. This
  covers `--attach <job_id>` with and without a receipt, `--attach-deck`
  (selected decks only), and `--attach <batch-shards.json>` with and without
  `--collect-partial`, where every shard is compared before the first is
  collected. A job killed at its ceiling is refused before any unit is
  recovered. A deck whose digest in the receipt or shard map (`deck_inputs`)
  still matches needs no read from the fleet; otherwise the job's `inputs/`
  is downloaded once. A deck whose uploaded files cannot be read is still
  collected, with a new `warning` unit diagnostic,
  `attach_files_not_compared`. Request settings (`timeout_s`, `outputs`,
  `models`, `options.ngspice_init`) and files the worker reads in place
  (`host_resolved`) are not compared; `docs/cli/sim.md` no longer implies
  that a deck-list attach checks the receipt's `request_sha256`.

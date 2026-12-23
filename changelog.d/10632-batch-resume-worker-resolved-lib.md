- **`klt sim --backend batch --resume` no longer mixes corners from two
  versions of a worker-resolved `.lib`** (#10632). When the netlist loads a
  library that the worker reads from its own PDK (under `models.pdk_root` or
  the submitter's `$PDK_ROOT`, also from an included file), the client cannot
  tell whether the file changed since the earlier run. `--resume` could then
  put old corners beside new ones, or replay a finished run, without a word. It
  now refuses the retained shard map or completion record with
  `resume_fingerprint_mismatch` and names the library, runs checkpointed
  corners again, and submits a new job instead of re-attaching to a finished
  one. This applies even when the library did not change, as it already did for
  an `.include`. `--attach` still collects an unchanged submission, and decks
  whose libraries ship with the job resume as before.

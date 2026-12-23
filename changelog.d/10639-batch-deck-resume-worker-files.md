- **`klt sim --backend batch --resume` runs a deck again when it loads a file
  only the worker can read** (#10639). A deck-list unit whose `.include`,
  `.lib` or `pre_osdi` target is under `models.pdk_root` or named through
  `$PDK_ROOT` was skipped even if that file had changed on the worker, for
  example with a new runner image. The report could then combine results from
  two versions without a word. Such units now run again, even when nothing
  changed, and a notice on stderr names the files. Units whose files all ship
  with the job are still skipped, and the `--retry-interrupted` and
  `--capacity-retries` passes of one `--batch-set` run keep the units that run
  finished.

- **`klt sim --resume` (local) keys the PDK include the engine is handed**
  (#10556). For an `.include $PDK_ROOT/<rel>`, the `ngspice` deck writer puts
  the install resolved for `models.pdk` / `models.pdk_root` in place of
  `$PDK_ROOT`, but the resume key expanded the target from the environment.
  With `$PDK_ROOT` naming another tree, editing the pinned install's file left
  the key unchanged: `--resume` reused corners simulated from the old bytes
  beside corners simulated from the new ones, with status `pass` and no
  notice, and the report's `runner_sha256` (#10544) gave the new file's digest
  for all of them. The key now reads the same pinned root as the deck writer.
  It holds content digests, so a checkpoint still resumes where both roots
  held the same bytes; one written where they differed is rerun once. The
  exception: if the pin has since moved to the tree `$PDK_ROOT` named when
  such a checkpoint was written, its corners are still reused, so run without
  `--resume` then. A run
  with a pinned install and `$PDK_ROOT` unset, which could never resume, now
  can. `xyce` runs and requests that resolve no install read the environment,
  as before.

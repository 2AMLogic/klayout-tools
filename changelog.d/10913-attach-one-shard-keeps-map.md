- **`klt sim --attach <job id>` on one shard of a sharded `--submit-only`
  keeps the shard map, so its sibling shards stay collectible** (#10913).
  Collecting a single shard by its job id in the submit's own `-o`
  directory deleted `batch-shards.json` and wrote `batch-complete.json`,
  although the other shards had not been collected: the run was treated as
  finished because it counted only the corners it was given, which is that
  one shard's. `--attach <batch-shards.json>` was then refused with
  `resume_fingerprint_mismatch`, and the file recording the sibling job ids
  was gone (the jobs themselves were untouched, so a kept job id could still
  collect them). The same happened when `options.require_pdk_match`
  withheld that shard's result. A bare job id that the `-o` directory's map
  lists now behaves like the shard-map attach: the map stays and no
  completion record is written for the whole run. An unsharded
  `--attach <job id>`, an attach into another directory, and a blocking
  sharded run that collected every shard are unchanged.

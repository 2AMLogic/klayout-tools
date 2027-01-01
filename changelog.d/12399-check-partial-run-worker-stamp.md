- **`klt sim --check` verifies the collected corners of a partial split run**
  (#12399). A shard that never returned (refused with `batch_no_capacity`, or
  unfinished under `--collect-partial`) keeps a `null` slot in
  `environment.remote.fleet[]`. That slot was counted as a worker with no PDK
  stamp, so no worker stamp was accepted and a literal `$PDK_ROOT/` include
  stayed `indeterminate` although the finished shards had recorded one. A shard
  that supplied no result no longer has to carry a stamp, when every corner
  that ran names a recorded job. `pdk_stamp.covers` lists the corners the stamp
  covers and those it does not. A shard that supplied results without usable
  worker evidence, and shards with differing stamps, are still not accepted;
  complete reports are judged as before.

- **`klt sim --resume` on a sharded batch run no longer leaves stale shards
  in the shard map** (#8440; `batch-shards.json` fields and `schema_version`
  unchanged). A resume re-splits the outstanding units under the new shard
  count, but the rewritten map kept every entry of the prior map: `hosts`
  said 83 while `shards[]` listed 98, the extra entries being old job ids
  whose units the new shards already covered. The map now has exactly
  `hosts` entries with disjoint units; a map written by an older client is
  repaired by the next flush, and the "submitted but never launched" notice
  counts only shards below `hosts`. `--attach --collect-partial` already
  stopped at `hosts` and never probed the tail.

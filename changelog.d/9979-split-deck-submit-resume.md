- Re-running a split deck-list `klt sim --submit-only` resumes the jobs in
  its shard map after a capacity refusal. The error lists each unfinished
  shard and its job ID. A retry launches the outstanding shards, preserves
  their IDs, and reports any launch whose outcome is unknown. The same
  map supports partial collection and a later full attach in deck order.
  A mismatched request, job location, or unverifiable upload fails before
  dispatch. [Issue #9979](https://github.com/2AMLogic/klayout-tools/issues/9979).

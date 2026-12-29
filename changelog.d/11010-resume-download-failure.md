- **`klt sim --backend batch --resume` no longer pays for new jobs when the
  output download of one finished shard fails while a sibling's succeeds**
  (#11010). The harvest held a failed shard's units back only for a failed
  `job.json` lookup, so a download that was throttled, denied, timed out or
  could not be spawned left them outstanding; once a sibling shard was
  collected, dispatch split them anew, found no recorded job for them and
  launched again, and the sweep completed on the replacement jobs and dropped
  the original job ID from `batch-shards.json`. Such a shard is now held: the
  successful shard's units are reported, each held unit reads `lost_shard` with
  a message naming the recorded job and an `--attach <batch-shards.json>`
  recovery command that also works for a multi-host request, no new job is
  launched, and the map keeps the job ID so a later `--resume` with a
  working download collects it. A shard whose outputs are confirmed absent
  (`batch_outputs_missing`) or whose report is unreadable
  (`batch_report_invalid`) is still replaced, now by one new job carrying its
  outstanding units when the host and job size limits allow it; before, a
  collected sibling freed a second host and the units were split across two
  new jobs. That replacement's `fleet[]` entry reports `resumed: false`, on a
  single host too. If transport errors prevent
  every download, the map retains all job IDs and no new jobs launch. The
  report now gives each held unit a `lost_shard` diagnostic.

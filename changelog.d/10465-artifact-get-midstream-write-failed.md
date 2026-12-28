- **`klt artifact get` reports a local write that fails mid-download as
  `write_failed`, not `transfer_failed`** (#10465). When the disk filled
  (`ENOSPC`) or a file-size limit was reached (`EFBIG`) partway through a
  download, `get` and `get --all` exited `1` with `error.code:
  "transfer_failed"` and the message `presigned GET transfer failed:
  OSError`, which pointed a retrying caller at the network. The code is now
  `write_failed` and the message is `cannot write <file>: <OS reason>`,
  naming `OUT`, the failing entry's file under `DIR` for `--all`, or the
  temporary file for `-o -`. A connection that drops mid-download is still
  `transfer_failed`. As before, the temporary file is removed and an existing
  output keeps its bytes. `klt sta` and `klt signoff` fetch stored objects
  the same way and name `write_failed` in their own refusals. A caller that
  matched `transfer_failed` to detect a full disk must match `write_failed`
  instead; no `schema_version` bump.

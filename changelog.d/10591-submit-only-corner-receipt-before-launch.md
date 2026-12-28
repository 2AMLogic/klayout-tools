- **`klt sim --submit-only` of a corner request records its job before paying
  for it** (#10591). The submit receipt (`batch-receipt.json`) is now written
  before the launch, with `state: "launching"`, and completed once the job is
  launched, as a blocking run (#10567) and a deck list (#10669) already do. It
  used to be written only after the launch, as a courtesy: when that write
  failed, on a full disk or through a stderr on the same full disk, the paid
  job was named only by the submit record, which `--resume` does not read, and
  the next `--resume` launched a second job for the same corners.
  **Behaviour change:** a corner `--submit-only` whose receipt cannot be
  written is now refused before anything is spent, with
  `error.code: "batch_receipt_unwritable"`, and a later `--resume` submits
  afresh, exactly once. A `--submit-only` that returns a job id has a receipt
  naming it whatever its disk or stderr did after the launch, so `--resume`
  re-attaches to that job instead of launching another.
  **Behaviour change:** a corner request, blocking or `--submit-only`, no longer
  replaces a `batch-receipt.json` that cannot be read or parsed; it is refused
  with `error.code: "batch_receipt_unreadable"` before the launch. A readable
  earlier receipt is kept in `batch-receipt.json.previous` until the new launch
  succeeds, and is renamed back when nothing was launched, even on a full disk.
  The receipt of a
  corner `--submit-only` gains `launch_started_at`; the `--submit-only`
  payload is unchanged. A deck list's `--submit-only` receipt now carries
  `launched_at` in the same ISO-8601 form as its blocking receipt, and a
  receipt completion that fails through a full-disk stderr no longer raises
  after the launch.

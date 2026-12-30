- `klt sim --backend batch` now reports that no launch is outstanding when
  interrupted during a report-only launch check or the wait after a capacity
  refusal, or while the job is being recorded for launch; in that last case
  the earlier receipt is put back. Interrupting a paid launch still reports
  its outcome as unknown and keeps the job ID for `--resume` (#12145).

- **Concurrent `klt equiv` proofs in one request directory now use their own
  artifacts** (#11349). Writers serialize, including siblings launched by a
  PEX measurement command. Each engine writes into a retained directory under
  `.klt/equiv/runs/`, named by the new `artifacts.attempt_dir` field, so a
  subprocess that survives its CLI cannot overwrite a later proof. The flat
  report paths are plain files updated when a run finishes. A failed or killed
  sequential retry keeps the last committed stage-1 checkpoint resumable, and
  checkpoints from earlier releases still resume. Contention lasting ten
  minutes returns `outdir_locked`.

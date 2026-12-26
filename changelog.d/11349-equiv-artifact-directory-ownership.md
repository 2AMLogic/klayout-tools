- **Concurrent `klt equiv` proofs in one request directory now use their own
  artifacts** (#11349). Writers serialize, including siblings launched by a
  PEX measurement command. Each engine writes into a retained directory under
  `.klt/equiv/runs/`, so a subprocess that survives its CLI cannot overwrite
  a later proof. Existing report paths select the current attempt for each
  engine. Sequential resume publishes the stage-1 record and its evidence
  together and can adopt valid checkpoints from earlier releases. Contention
  lasting ten minutes returns `outdir_locked`.

- **`klt sim` warns when a resistor mismatch model is centred off the nominal
  value** (#11914). On IHP-Open-PDK v0.3.0 the `rsil`/`rppd`/`rhigh` draws
  under `res_*_mismatch` are `gauss(1, 1, ...)`, so gated (`mm_ok=0`) and
  sampled resistors alike sit at +1 sigma of `rsh`, `w` and `l` rather than at
  the `res_<corner>` value. A run reading such a model now carries a
  report-level `res_mismatch_offset` warning in `diagnostics[]`, with or without
  `monte_carlo.instances`, including under `--dry-run`. The PDK model is not
  patched, and simulation inputs and measured values are unchanged.
  IHP-Open-PDK v.0.4.0's model draws around zero and raises no warning.

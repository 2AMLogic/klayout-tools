- **`klt netlist` exports when `$HOME` is unwritable** (#9734). xschem creates
  `$HOME/.xschem` before it reads any rc file and exits when it cannot, so on a
  host with a read-only, missing or unset home directory the export ended with
  `xschem produced no fresh netlist file`. `klt netlist` now launches xschem
  with `HOME` set to the run's private scratch directory whenever `$HOME` is not
  a writable directory; the scratch is removed with the run. A writable `HOME`
  is passed through unchanged, so `~/.xschem/xschemrc` is still read, and klt's
  own environment is never modified.

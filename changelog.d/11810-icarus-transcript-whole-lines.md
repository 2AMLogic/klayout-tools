- **Icarus transcripts from `klt functional-verification` keep every line
  whole** (#11810; no `schema_version` bump). `vvp`'s block-buffered stdout
  and unbuffered stderr share one transcript, so a record such as
  `VPI error: Could not insert intermodpath!` could land in the middle of
  another line, splitting SDF diagnostics and bench `$display` output; a
  rejection split that way was not counted by the SDF gate. Every Icarus run,
  cocotb or Verilog-bench, now starts `vvp` with `-i` (unbuffered stdout), and
  a cocotb run also sets `PYTHONUNBUFFERED=1` in the simulator's environment
  unless `request.env` or the caller's environment already sets it. No
  external tool (`stdbuf`) is needed. A bench that prints a very large volume
  pays one write call per print. Because output now reaches the file as it is
  written, a rejection that follows an unterminated `$write` or `print` shares
  its line; the gate counts it when Icarus's `port1` line follows.

- **Fixed** (#10268, additive — `klt sim` `schema_version` unchanged): an
  off-host (`remote`/`batch`) job now reads a trailing `;`/`$` comment on a
  netlist's `.include`/`.inc`/`.lib` line as a comment, not as part of the
  target. `.include dut.spice $ the DUT` stages the file like the plain line
  (it was left for the runner to resolve as a `$` variable and never
  shipped), a commented `.lib <file> <section>` gets its uncommented form's
  rewrite or named refusal, and a file-bearing `.lib` split across `+`
  continuation lines, in the netlist or a staged model file, is refused at the
  `.lib` line before upload instead of shipping the submitting host's absolute
  path. A quoted filename keeps a `;`, `$` or space of its own, a quote inside
  a bare filename no longer hides the comment, and the local resume key reads
  the same lines the same way.

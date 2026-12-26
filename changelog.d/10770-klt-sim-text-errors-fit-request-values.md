- **The remaining `klt sim` text errors show a request's control characters
  as visible escapes** (#10741's follow-up, #10770). `netlist not found` and
  `unsupported engine` were fitted in #10741; every other request error
  still printed the value it named raw, so a line break in a measurement's
  name, a model-library ref or `models.pdk` added a `status: pass` row a
  reader took for `klt`'s own, and an escape code reached the terminal. A
  request error's `--format text` line now fits every string of the request
  it read, kept from that one read so a piped or FIFO request is covered and
  not opened again -- in a single run, in `--regrade` and on a `--batch-set`
  refusal's member row -- and the same holds for the request's own path in
  `file not found`, for both paths of the `--report-out ... would overwrite
  member report` refusal, for the path in `could not write report to`, and
  for the job ids in a set's withdrawal, capacity-retry and stall notices.
  The `--batch-set` refusal keeps its one row per member. Text with nothing
  to escape is unchanged, and so are the JSON envelope, the JSON report and
  the exit codes. A value made of whitespace alone is left as it is: it
  cannot spell a forged row, and it is also what the refusal holds between
  its own rows.

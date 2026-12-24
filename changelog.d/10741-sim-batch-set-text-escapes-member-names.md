- **`klt sim --batch-set` text and two `klt sim` request errors now show
  control characters as visible escapes** (#10741): a set's text named each
  member by its file name as given, so an escape code in a name drove the
  terminal and a line break in it added a row that read as the set's own
  `status:` row. The member rows on stdout now show every C0, DEL and C1
  character of a name, job id, shard state, error code and message, and plan
  warning as the escape `repr` gives it (`\x1b[2K`, `\n`). A member's error
  message is fitted whole, so one that spans lines, such as a fleet command's
  output, is shown on the member's one row. On stderr the same holds for the
  member name in the set's resume, capacity-retry and `cancel-queued`
  notices, for each member name in the preflight refusal (its header and one
  line per failed member are kept), and for the value that `netlist not
  found` and `unsupported engine` name, `--regrade` included. Text with nothing to escape is
  unchanged, and so are the JSON report, the JSON error envelope and the exit
  status.

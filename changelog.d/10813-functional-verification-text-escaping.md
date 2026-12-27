- **`klt functional-verification` shows a control character in a test name as
  a visible escape in its text output** (issue #10813). The per-test rows,
  the `testbench:` line and a mutation's `killed by` name printed these
  values raw, so a name holding a line break added a line that read as a
  real result -- an extra `[passed]` row -- and an escape code reached the
  terminal. Each value now goes through the shared `escaped()` helper on its
  own: a line break, a carriage return, an escape code and every other C0,
  DEL and C1 character appears as the escape `repr` gives it (`\n`, `\r`,
  `\x1b`), on the line it was printed on. Ordinary names print as before,
  printable non-ASCII included. The assertion message and the `test_log
  tail` keep their own line breaks, and the JSON report and the exit codes
  do not change.

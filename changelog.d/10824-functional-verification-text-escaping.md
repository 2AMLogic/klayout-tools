- **`klt functional-verification` shows a control character in every value
  of its text output as a visible escape, and keeps a multi-line assertion
  message indented** (issue #10824). After #10813 escaped the test names,
  the `hdl_toplevel:` line, the engine version, a failed test's `error_type`
  and `error_message`, the log, results, coverage, trace and SDF paths, the
  `initial_state` clock, the SDF corner, a mutation's file, category and
  reason, and the `test_log tail` still printed raw: a line break in one
  added a line that read as a real result -- a forged `[passed]` or
  `status: pass` row -- and an escape code reached the terminal. Each value
  now goes through the shared `escaped()` helper on its own. An assertion
  message keeps its line breaks, each line after the first indented past
  the `error_type:` row, so a long one stays readable. The `--format text`
  error line shows the request and `--check` paths, an unsupported engine,
  a missing testbench module, Verilog top or RTL source the same way, and
  stays one line. Ordinary values print as before; the JSON report, the
  JSON `error.message` and the exit codes do not change.

- **`klt sim` refuses a non-finite value in `corners.variants[].sources`
  before any corner runs** (#10430, the follow-up to #10405). A variant's
  source value is a corner's supply voltage, and #10405 left this field to
  this issue. The `NaN`, `Infinity` and `-Infinity` literals passed
  `--dry-run` as `status: "valid"`, and a local run graded the corner
  `pass` with the output of the netlist's own supply, as if the variant had
  applied. An expression string that evaluates to one of them (`"1e999"`,
  `"1e999 - 1e999"`, `"1e308 * 10"`) was accepted the same way, and an
  integer too large for a `float` escaped as an `OverflowError` traceback.
  Each now raises `SimError` (exit 1) naming the variant, the source and the
  resolved value, for example
  `corners.variants['a'].sources['vdd'] must be finite (got nan)`, under
  `--dry-run` too and on every backend. When an expression references the
  source that holds the value, the refusal names that source, not the
  expression. Finite values, numeric and expression strings alike, are
  handled as before, and the refusals that predate this rule (a cycle, an
  unknown name, a malformed expression, division by zero) keep their wording.
  The check lives in the shared corner expansion, so the verbs that expand a
  request's corners through it (`klt corner-matrix`, `klt sim-plan` and
  `klt sim --op-lint`) wrap the same refusal in their own error. This closes
  the corner-request field #10405 listed as still taking the literals;
  `batch.poll_interval_s` and `batch.poll_timeout_s` remain as described
  there. Docs: `docs/cli/sim.md`'s "Non-finite numbers" section.

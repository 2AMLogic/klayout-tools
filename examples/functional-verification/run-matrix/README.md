# `testbench.runs` — several (testcase, plusargs) runs on one build

An 8-bit counter (`counter.v`) whose register has no initial value, built by
Verilator with `--x-initial unique` so it powers up at a randomised value, and
a two-test cocotb bench (`test_counter.py`) that must pass regardless of what
that value was: the reset clears it, then the count runs from zero and wraps
at 255.

```sh
klt functional-verification request.json
```

The request lists six runs — two testcases crossed with three runtime seeds
(`+verilator+rand+reset+2` plus `+verilator+seed+<n>`) — and `klt` builds
**once** and launches **six** fresh simulator processes against that build,
each receiving only its own testcase selection and plusargs:

```json
"testbench": {
  "module": "test_counter",
  "runs": [
    {"testcase": "test_counts_from_zero_after_reset",
     "plusargs": ["+verilator+rand+reset+2", "+verilator+seed+1"]},
    ...
  ]
}
```

The same matrix as ordinary requests would need six builds; with Verilator on
a flat gate-level netlist a build takes minutes while a run takes seconds.

In the report, `environment.runs` holds one ordered entry per run — its
effective `testcase`, `plusargs` and `env`, the outcome and counts, and the
`results_verilator_run<i>.xml` / `test_verilator_run<i>.log` envelopes — and
every `tests[]` entry carries `run_index`, so the repeated test names stay
attributable to their runs. See
[`docs/cli/functional-verification.md`](../../../docs/cli/functional-verification.md)
→ "Several runs on one build: `testbench.runs`".

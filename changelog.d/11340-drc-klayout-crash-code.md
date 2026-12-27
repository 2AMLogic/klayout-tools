- **`klt drc --engine klayout` codes a KLayout crash as `klayout_crashed`**
  (#11340, additive — `schema_version` unchanged, no new flag or request
  field). A native-deck run whose `klayout` died by signal before writing a
  report — a negative exit status or a complete `ERROR: Signal number: N` line —
  was an uncoded exit-`1` error a script could not tell from a deck that
  failed before `report(...)`, and nothing said the crash was worth a retry.
  The error envelope now carries `error.code: "klayout_crashed"`; the message
  still names the signal and keeps klayout's output, and adds that such a
  crash can be intermittent (the identical invocation has succeeded on a
  rerun) and that a lower thread count for the deck's DRC operations is one
  lever to try. The hint names no variable and confirms no cause: the
  thread-count global belongs to the deck (`$thr` in `sky130A_mr.drc`,
  `threads` in gf180mcu's, hardcoded `threads(4)` and no global in
  `sky130A.lydrc`), so `--deck-var threads=1` is not a universal fallback and
  klt does not check that a value took effect. A missing report with no
  signal keeps its uncoded error and gets no hint; a crash that leaves a
  report file behind keeps the deck-abort judgement. `--list-rule-categories`
  and a `--negative-control` fixture run keep the code. No automatic retry:
  `--repeat N` is still not one. See `docs/cli/drc.md`, "Engine crash:
  `klayout_crashed` and the deck's thread count".

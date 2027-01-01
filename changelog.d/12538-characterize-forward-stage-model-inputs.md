- **`klt characterize` forwards `options.stage_model_inputs` to every `klt
  sim` request it generates** (#12538): each cell's timing/power/leakage
  deck, each `--split-grid` leg and every constraint probe deck. The option
  was accepted and then dropped, so a `batch`/`remote` run that asked to ship
  its own model files ran with the runner image's, exited 0 and gave no
  sign. With `true`, `klt sim` now uploads the request's `models.lib` and
  host-local `options.osdi_preload` files with each job. `false` or absent
  adds no key, so those generated requests are byte-identical to before. A
  non-boolean such as `"true"` is an application error (exit 1) naming
  `request.options.stage_model_inputs`, raised before any testbench is
  written or simulated. The value is part of `--resume`'s reuse key.
  `docs/cli/characterize.md` gains a "Staging model inputs" section. It also
  states what is unchanged: an `options` key this command does not document,
  including a misspelling, is still ignored without a diagnostic.

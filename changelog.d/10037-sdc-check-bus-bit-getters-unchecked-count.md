- **`klt sta`'s `sdc_check` reads bus-bit ports in `[get_ports X[N]]` and says
  when `match` covered only part of the checked subset** (#10037, 2026-12-20;
  additive — **no** `schema_version` bump). The reader's tokenizer stopped at
  the first `]`, so `[get_ports data[3]]` split into two tokens and every I/O
  delay line for a bus bit was listed in `sdc_drift.unchecked` as
  `unsupported option or argument form` while `sdc_drift.status` still said
  `match`: "the SDC and the request agree" on the subset the reader could
  parse, indistinguishable from a complete comparison short of counting
  `unchecked` by hand. Getter arguments are now tokenized with balanced
  brackets, so `[get_ports data[3]]`, `[get_ports mem[1][0]]`,
  `[get_clocks clk[0]]` and `[get_pins bank/a[0]]` compare as those exact
  literal names; scalar getters, `[all_inputs]`/`[all_outputs]` and line
  continuations are unchanged. Braced names, several names in one getter,
  `[expr ...]`, unbalanced brackets and every other unsupported form remain
  unchecked. Each command also reads only its own flag pair: `-setup`/`-hold`
  on `set_input_delay`/`set_output_delay` and `-min`/`-max` on
  `set_clock_uncertainty` were accepted and then ignored, so such a line could
  read as a complete match; it is now an unsupported option and stays
  unchecked (this also applies to scalar names). The block gains `sdc_drift.unchecked_supported_count`, an
  integer (present even when zero) counting the unchecked lines whose command
  is in the checked subset; a command outside the subset does not count.
  `status` keeps its two values and the issue #7017 filtering, so a complete
  comparison of the checked subset is `status == "match"` **and**
  `unchecked_supported_count == 0`.

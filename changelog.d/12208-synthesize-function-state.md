- `klt synthesize` with `synthesis.preserve_state: true` now keeps each
  flip-flop bit inferred for function and task arguments, locals and results,
  and loop-header variables. The response maps normalized netlist identifiers
  back to their Yosys spellings, without host directories, in
  `netlist_name_map` (#12208).

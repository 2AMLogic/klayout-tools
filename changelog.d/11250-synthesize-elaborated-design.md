- **`klt synthesize` can write the design as elaborated, before any mapping**
  (#11250). A structural rule is often checked twice — on the elaborated
  design, to see which word-level operator cells exist, and on the mapped
  netlist — and only the netlist had an output, so a consumer had to run
  `yosys` by hand with a script that could drift from the request. Setting
  `outputs.elaborated_design: true` makes the run add two Yosys invocations
  that repeat the production front end (the same sources, `sv_frontend`
  conversion, `defines`, `parameters`, library cells and macro
  declarations, then `chparam`, `hierarchy -check -top -purge_lib` and
  `proc`) and writes `<top>_elaborated.json` (`write_json`) next to the
  netlist. Word-level cells such as `$add` survive and the hierarchy is not
  flattened. The file holds the design and only the blackboxes it
  instantiates. The first invocation extracts their declarations by input
  library. The second reads those interfaces in production order and binds
  instances before assigning stable port numbers. Adding or changing an
  unused Liberty cell leaves the digest unchanged when the wiring is the
  same, including for designs with registers or directly instantiated
  library cells (#11304). The response's additive `elaborated_design_path`,
  `elaborated_design_sha256` and `elaborated_design_script_path` name the
  file, its digest and the side script. For sources inside the repository
  the file holds no absolute host path and two checkouts of the same tree
  give the same digest on the same Yosys build, with a defaulted `run_id`;
  an `sv2v` conversion or a LEF-derived macro stub, which live in the run
  directory, are named bare so the run is not part of the digest. The
  digest depends on the Yosys build. A run that cannot produce the file
  fails with the usual error envelope; a non-boolean value is refused before
  any engine runs; with the field absent or `false` there is no extra
  invocation and no new field. `--rerun` compares the digest. Under the
  file-size ratchet `_strip_signed_qualifiers` moved from `synthesize.py`
  to `synthesize_netlist_normalize.py` (re-exported). See
  `docs/cli/synthesize.md`, "`elaborated_design`: the design before
  mapping".

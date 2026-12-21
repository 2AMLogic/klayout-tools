- **`klt sim` `monte_carlo.instances` works on the `batch` and `remote`
  backends and reaches a DUT kept in a flat `.include`
  (#10175).** Per-instance mismatch selection was refused up front on an
  off-host backend, and it only ever looked at the request netlist's own
  `X` cards, so a circuit body that `.include`d its DUT (the documented
  netlist convention) could not select any device: every glob read "matches
  no top-level X instance". On a host whose policy sends Monte Carlo grids to
  the batch fleet the feature was therefore unusable. Now the gate reads the
  body as ngspice does — every top-level, design-owned `.include`/`.inc` is
  spliced in recursively, and one case-insensitive `include`/`exclude` list
  applies across the body and its fragments — and, for the wrapper-mode
  families (sky130, gf180mcu), it runs on the orchestrating host for every
  backend: a `remote`/`batch` job stages the gated copy with its include
  closure and the worker-bound request drops `instances`, so no worker gates
  a second time. One job and a fleet shard both keep their requested sample
  IDs and seeds, and `$KLT_SIM_BACKEND=batch` keeps such a run on `batch`.
  Instances inside `.subckt` bodies, `.control` blocks and PDK model libraries
  stay outside the selection. The gated copy is written to a temporary
  directory, so each relative file reference the body and its fragments carry
  is pinned to the file it named beside its carrying file: `.include`/`.inc`,
  `.lib <file> <section>` (quoted or bare, any case, across a `+`
  continuation) and `source` in `.control`. `.lib <section>` definitions,
  `osdi`/`pre_osdi`/`load` and XSPICE `file=` parameters are left as written:
  they name no file, or ngspice resolves them in the working or deck
  directory, which the splice does not change. A pinned path exists on the
  submitting host only, so a `remote`/`batch` run ships a pinned
  `.include`/`.inc` and refuses every other pin, by file and line, before any
  upload.
  The report still cites the request's own files: `environment.netlist_sha256`
  and `netlist_closure` are unchanged in meaning on every backend, and
  `environment.monte_carlo.instance_mismatch` keeps its shape. ihp-sg13g2
  (instance-parameter mode) is unchanged: gated on local backends, refused on
  `remote`/`batch`. A closure past the stager's caps (64 files, 32 MiB) is
  refused rather than gated in part. Verified on ngspice-47 with sky130A: with
  the DUT in a flat include and `include: ["xm1"]`, `v(d)` of the randomised
  device moved between two seeds (`5.34e-02` → `4.69e-02` V) while `v(d2)` of
  the gated one stayed `4.954606e-02` V.

- **`klt place-and-route` reports and contains the repeaters its repairs
  insert beside a hard placement fence** (#11303, additive — no
  `schema_version` bump). `repair_design`, `repair_timing` and
  `clock_tree_synthesis` insert buffers after a fence is installed and,
  measured on OpenROAD `26Q3-1510-g6cb3f2b704`, none of them adds its buffers
  to the fence's group, so a buffer on a net between two of the fence's own
  cells could be legalized outside the fence. For a request with a hard
  fence, each `place`/`cts` stage now binds every inserted repeater the fence
  qualifies for -- an upstream member driver, or downstream loads that are
  all members, traced through inserted repeaters, with a top-level port an
  external endpoint (an output port is a load outside the fence, and so is a
  bidirectional macro pin) -- to the fence's OpenDB group before
  `detailed_placement`, which keeps it inside, and writes a per-stage
  connectivity model that the response's new `fence_audit` field reads: per
  fence and per completed `place`/`cts`/`route` stage, the qualifying
  repeaters whose origin ended up outside `region_um` (`[]` once checked and
  clean), each with `qualified_by` (driver, loads or both), the traced
  `driver` and `loads`, and the `group` it ended in. The hard fence check
  now judges the members recorded when the fence was installed, whatever
  `+ SOURCE` a DEF floorplan gives them: a glob fence's `matched`, `bbox` and
  `within_region` count those members only, so a
  buffer inserted later under a child's prefix (`u_child_0/place125`) no
  longer fails the run as a member outside the fence; `fence_audit` reports
  it instead. `--resume` keeps each stage's model as a stage artifact, so a
  resumed run reports the same findings as a fresh one (a missing or
  truncated model re-runs its stage). A request without a
  hard fence, guides included, emits the Tcl it did before and gets no
  `fence_audit` field. Measured on the two-child `sky130_fd_sc_hd` fixture
  with `constraints.max_fanout: 2`: with the binder off, 38 repeaters
  qualified per fence at `place` and 48 at `cts` and `route`, and every one
  sat outside its fence; with it on, every one ended inside and `fence_audit` is empty at
  every stage. See `docs/cli/place-and-route.md`, "Inserted repeaters".

- **`klt sim` resolves a nested relative `.include` the way ngspice does** (#10229).
  Measured on ngspice 46 and 47: the engine keeps the directory of every file
  it has read so far, in read order, and resolves a relative target inside an
  included file by trying the working directory, then those directories,
  loading the first file that exists -- so a copy beside the netlist, or in a
  directory an earlier sibling include brought, beats the copy beside the
  carrying file. The off-host stager, the report's `environment.netlist_closure`
  and the `monte_carlo.instances` gated copy resolved beside the carrying file
  instead, so a `batch`/`remote` run staged a different file than a local one,
  and a gated run simulated a different circuit than the same request without
  a selection -- or failed on every sample when the target existed only beside
  the netlist. All three now share the one search and walk the closure in the
  engine's read order: the gated copy loads the files ngspice loads for the
  netlist where it lies, and a gated request whose closure has a
  relative target that resolves nowhere is refused before any corner runs.
  The mismatch gate uses that search when splicing flat design includes.
  The report and resume key cover files read through netlist library sections.
  Existing reports and checkpoints for decks with netlist `.lib` sections or
  shadowed nested includes re-hash once, so `--check` reports drift and
  `--resume` re-runs the affected corners.
  Staging ships non-PDK body environment includes with their dependencies
  and refuses unreadable design targets before upload. Gating and staging
  refuse a relative include inside a readable PDK file if it resolves to
  a design file whose directory would be lost when the netlist moves.
  The corner's own netlist copies (a `$VAR`/`~` include in the body, or
  `supply_waveforms`) keep the netlist's directory in that search too: a
  closure file is copied beside the deck only when reading it from where it
  lies would load something else.

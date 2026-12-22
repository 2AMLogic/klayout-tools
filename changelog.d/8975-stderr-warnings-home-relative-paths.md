- **`klt sim` warnings name a path under the home directory as `~`** (issue
  #8975, additive — no `schema_version` changes; only the wording of
  existing strings changes): the PDK-ambiguity warning (`2 installs provide
  PDK variant ...; read ~/.ciel (search root: ~/.ciel), skipped ~/.volare
  (...)`) and the two `.spiceinit` warnings (`this run reads the ambient
  init file ~/.spiceinit`, `... replaces (does not merge with) the ambient
  init file ~/.spiceinit`) printed the expanded `$HOME`, so a stderr file
  committed beside a run's report published the user name of whoever ran
  it. A root under `$HOME` is now shown the way the `resolved_via` labels
  beside it already spell it; a root elsewhere (`/opt/pdk`) stays absolute.
  `klt netlist`'s `pdk.ambiguity_warning` string shares the formatter and
  changes the same way (`string | null` unchanged). The report JSON
  (`provenance.pdk.ambiguous_sources`, `environment.ngspice_init`) is
  unchanged. `klt env-provenance lint-envelope` still reads JSON report
  envelopes only; `scan` already reads a captured stderr file, and now
  finds nothing to flag in these three lines.

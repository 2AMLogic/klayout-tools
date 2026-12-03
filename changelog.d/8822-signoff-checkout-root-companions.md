- **Fixed** (#8822, `klt signoff` T1 items 1, 6 and 11; additive — **no**
  `schema_version` bump, no new reason string, no manifest schema or CLI
  change): a file-backed citation graded from outside its checkout now
  resolves the companions its report names by a plain **checkout-root-relative**
  path exactly as it does from the root. A producer invoked from its checkout
  root records a `generic` envelope's `provenance.input.path`, a `klt yield`
  report's `samples` and a `klt erc` report's `spec` relative to that root.
  Issues #2197 and #2608 taught the grader to look beside the report as well,
  but a caller whose cwd was anywhere else still lost the binding: the same
  manifest graded `met` from the checkout and `unmet` with
  `unverifiable_provenance` (an anchored generic item), a null
  `citation.content_hash` (an unpinned yield citation) or `unmet` with
  `supply_spec_incomplete` (item 11) from the checkout's parent directory.
  Each lookup now also tries the path relative to the **evidence file's own
  checkout root**, discovered per report, so a fleet's blocks each resolve
  against their own. Generic input and yield samples keep their git-index
  basis and every existing report-relative and cwd fallback; where several
  candidates hold a same-named document a matching digest still decides,
  never a name, and an edited input, samples document or spec still fails
  against its recorded pin.

- `klt erc`'s `run_erc` now reads as a stage list instead of one 760-line
  function: the report's `provenance` block is built in the new
  `klayout_tools.erc_provenance` module, and the per-gate antenna loop, the
  tie/substrate stage and the coverage-to-status roll-up are named helpers.
  The report JSON, CLI flags and finding semantics are unchanged (#8840).

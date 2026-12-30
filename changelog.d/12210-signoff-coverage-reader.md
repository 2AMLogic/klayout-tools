- Removed the single-key signoff coverage-disclosure reader. Python callers can
  use `klayout_tools.signoff_coverage_ratchet.read_coverage_ratchet(manifest)`
  to read the effective disclosure settings and any validation problem (#12210).

- **`klt erc --antenna-only` reports the antenna verdict without the tie and
  connectivity work** (#12120). It is the mirror of `--findings-only`: no tie
  extraction, substrate pass or connectivity rule runs, the skipped work is
  listed in `erc_coverage.skipped`, `erc_status` is `not_checked`, and
  `klt signoff` does not count the report as a passing `erc` run.

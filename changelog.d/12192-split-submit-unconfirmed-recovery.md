- **A split deck list's failed `--submit-only` now says how to recover its
  unconfirmed shards** (#12192). When shards are left `launching` (an
  interrupted or timed-out launch), the message says that repeating the submit
  launches nothing for them, names every such job ID, and prints the check,
  `--attach --collect-partial`, `--cancel` and `--resume` steps. Launch
  behavior and error codes are unchanged.

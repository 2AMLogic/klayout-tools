- Sharded `klt sim --resume` retries corners skipped by the fail-fast probe
  or wall-clock budget after the corresponding limit is raised. Keeping the
  same limit reuses the whole shard’s skip report without another launch (#10610).

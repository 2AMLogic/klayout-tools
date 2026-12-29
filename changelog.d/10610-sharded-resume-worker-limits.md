- Sharded `klt sim --resume` retries corners skipped by the fail-fast probe
  or wall-clock budget after the corresponding limit is raised. Keeping the
  same limit reuses the whole shard’s skip report without another launch.
  Completion records from earlier versions judge each skip by the latest job
  that ran it, and are refused if no job can be named. A single job that
  orphaned all its corners is replaced instead of re-attached. A retry from such
  a record counts as a new round in the run history, and a shard map it leaves
  decides only the units that map lists (#10610).

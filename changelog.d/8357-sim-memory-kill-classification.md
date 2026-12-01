- **`klt sim` says whether a `SIGKILL` was a memory kill, on stated evidence**
  (#8357, additive -- `schema_version` unchanged). `engine_killed` used to
  name three equally weighted causes for any signal; it now names the pool
  width and host memory (`MemAvailable` of `MemTotal`) on every kill, and on
  `SIGKILL` the corner gains `memory_kill`: `kernel_oom_counter` when the
  host's own cgroup `oom_kill` counter rose during the run, both samples from
  the same counter file (reported), else
  `declared_footprint_exceeds_host` when `workers x options.mem_per_worker_mb`
  exceeds the host's available memory (inferred, labelled probable). A kill
  matching neither keeps today's message and carries no field; any other
  signal is never a memory kill; neither basis names a victim unit or an RSS.

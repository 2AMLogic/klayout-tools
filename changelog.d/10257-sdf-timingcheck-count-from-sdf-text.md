- **`klt functional-verification` reports every dropped `TIMINGCHECK` section** (#10257).
  `environment.sdf.dropped.timingcheck.count` is now the number of `TIMINGCHECK`
  sections in the SDF handed to the simulator. It was counted from the transcript,
  where a cocotb log line can split one of `vvp`'s warnings under a captured stdout
  and cost the count one section; since each warning echoes the SDF's absolute path,
  the same project reported 299 or 300 of 300 sections depending only on the length
  of its run directory. The count is now the same at any path length and once per
  build however many seeds ran, with no `stdbuf` workaround; the transcripts' own
  warning count only raises it. The pass/fail gate is unchanged: a well-formed
  `SDF ERROR` still fails the run.

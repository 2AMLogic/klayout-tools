- `klt equiv --resume` no longer adopts a `yosys-sequential` stage-1 record
  whose `blacklist` names a top-level port of the committed netlist, or whose
  ports cannot be read. The record is discarded with a
  `resume_stage_record_discarded` warning and stage 1 re-runs under the
  current port parser, so a false `equivalent` committed before a port-parser
  fix such as #10963 does not survive the fix (#10975).

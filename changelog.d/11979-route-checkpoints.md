- **`klt place-and-route` keeps a checkpoint of every completed
  `detailed_route` pass** (#11979). The `route` stage writes
  `<top>_route_pass_<i>.odb` as soon as each pass returns, through a `.tmp`
  and an atomic rename, so a repair reroute that does not converge or a run
  stopped by `stage_timeout_s` no longer discards a clean initial route. The
  `route` entry of `stages[]` lists them as `route_checkpoints` (pass,
  ODB, DRC report, violation count); a failed route error carries the same
  list as `error.route_checkpoints` and a clause naming each. `--resume
  --route-checkpoint <pass>` finishes the stage from one without repeating
  the earlier passes -- with `max_antenna_repair_iterations: 0`, with no
  `detailed_route` at all -- and changed inputs refuse the checkpoint. The
  record `<top>_route_checkpoints.json` binds the checkpoints to the
  stage's inputs; `max_antenna_repair_iterations` and
  `antenna_repair_ratio_margin` leave the stage-record hash, since no stage
  before `route` reads them.

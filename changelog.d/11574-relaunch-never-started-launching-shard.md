- **`klt sim --resume` launches a never-started `launching` shard again under
  its recorded job id instead of submitting its units under a new one**
  (#11574; no `schema_version` bump -- the shard map stops writing
  `unstarted_waited_at`, and a stamp an earlier client left is ignored and
  cleared once the job is seen launched). A sharded run whose map holds a
  `launching` entry with a *known* launch outcome -- left by a client older
  than #10665, or by a launch that failed other than by a timeout or a
  refusal -- used to need two `--resume` runs: the first waited 600 s and
  stamped the entry, the second submitted those units under a fresh job id,
  and a later `--resume` could not recover the recorded job at all. Such an
  entry now follows the rule a single-job receipt in `launching` already
  followed (#10567): `--resume` checks the fleet's inventory and the job's
  `status.json`, waits until the launch can no longer land, and unless an
  instance is listed, a status is published or the entry says
  `allocation_confirmed`, launches the recorded job again under its own id,
  uploads nothing again, and collects it in the same run -- for one request
  and for a `--batch-set` member alike. The window is 600 s from
  `launch_started_at` when the inventory is readable and does not list the
  job, and 1800 s when the inventory cannot be read, since then only age is
  left; a resume that comes sooner says so on stderr and looks again every
  30 s. Evidence found during the wait records the shard `launched`, so no
  later `--resume` launches it again; a status read that fails other than
  "not found" (throttling, `AccessDenied`) authorizes no launch: the shard is
  reported lost with the reason and its entry is left as it was. A launch
  refused for capacity returns the entry to `submitted` under the same id, as
  before. Every repeated paid attempt is marked `launch_outcome_unknown` from
  its own `launch_started_at` before its command runs, so a client killed
  during it is never answered by a second launch. `--attach` and
  `--collect-partial` still launch nothing for a `launching` entry, and a
  shard whose paid launch timed out is still only ever confirmed, never
  launched; its `lost_shard` diagnostic now names the way out, since
  `--cancel` is refused for a job that never got an instance: run the same
  request without `--resume` to submit its units again. See
  `docs/cli/sim.md`, "Sharded resume re-attaches to jobs that already ran".

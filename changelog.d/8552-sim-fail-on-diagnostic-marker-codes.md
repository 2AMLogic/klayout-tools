- **`klt sim` exits `1` when `options.fail_on_diagnostic` names a
  post-grading record** (#8552): `waveform_too_large`,
  `convergence_retry`, `waveform_vectors_missing` and
  `waveform_vectors_unsupported_worker` are attached after a corner's status
  is settled, so the option's match, which runs before grading, could never
  see them. They were nonetheless accepted as selectable codes, and a request
  listing one graded every corner exactly as if the entry were absent -- an
  accepted, inert selection that read as a binding policy. Naming any of the
  four is now an application error, raised up front like a typo'd code:
  `klt sim` fails before any corner is dispatched with
  `options.fail_on_diagnostic cannot select <code> (emitted, never
  selectable codes: ...)` on stderr and exit `1`. The same holds for the
  `--fail-on-diagnostic` flag. **Behaviour change:** a request that exited
  `0` with one of these entries listed now exits `1`. Remove the entry to
  restore the previous behaviour; the grading is identical, because the entry
  never affected it. An unknown code keeps its separate `unknown diagnostic
  code` error, and a selectable code a run does not emit stays a no-op. No
  JSON field changes. See `docs/cli/sim.md` "Failure classification".

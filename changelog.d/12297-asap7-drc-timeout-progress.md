- **A timed-out native DRC run names the rule or section it reached** (#12297).
  The packaged ASAP7 deck prints a flushed progress line per DRM table and
  costly rule; `klt drc --engine klayout` reports the last one in the timeout
  message and in `error.last_progress`, and leaves the lines out of
  `deck_output`. `docs/design/asap7-drc-runtime-profile.md` attributes the
  deck's slowdown on large flat routed blocks to four via enclosure rules; it
  does not speed them up. A failed
  `--list-rule-categories` run keeps the underlying error's JSON fields.

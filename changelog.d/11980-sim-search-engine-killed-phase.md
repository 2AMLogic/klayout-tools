- **`klt sim` says how far a `search` corner got when ngspice is killed by a
  signal** (#11980). The `engine_killed` message of a corner with a
  `measurements[].search` entry now carries `[search_not_started]`,
  `[search_unfinished]` (naming the search whose final state was not printed)
  or `[search_finished]` (every search printed its state, so the signal came
  afterwards), so a caller can tell whether a reported bracket came from a loop
  that ran to its end. A finished token needs the printed state in the captured
  log; lost output gives the weaker statement. The generated deck of a search
  corner gains one `echo` marker per search. Corners without `search` have the
  same deck and message as before, and grading is unchanged. This does not fix
  the crash itself.

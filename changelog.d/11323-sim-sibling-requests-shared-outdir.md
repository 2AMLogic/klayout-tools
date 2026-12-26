- **`klt sim` names the remedy when sibling requests contend for one default
  outdir** (#11323). Every request in a directory defaults to the same
  `.klt/sim`, which one run owns at a time and in which one batch job's
  receipt lives, so a second `--submit-only` from that directory -- each
  holds the directory through its `--wait-for-capacity` wait -- was refused
  with a bare `output directory '...' is owned by another run (pid ...);
  wait for it to finish and retry`. When the refused directory is that
  default, the message now ends with `or pass a distinct -o/--outdir per
  request (every request in one directory defaults to the same .klt/sim;
  --attach takes the same -o)`. It is also added for a blocking run or an
  `--attach` refused on the shared default; a `commands` request (no
  `--attach`) omits the attach clause, a `--plot` run is also told to use a
  plot directory of its own outside `.klt/sim`, and a `decks` `--attach` of a
  shard map kept in the default, a run refused on a directory it chose with
  `-o`, or on an ancestor or descendant of another run's, keeps the plain
  message. `error.code` stays `outdir_locked`, and the `pex`, `sta` and
  `place-and-route` messages are unchanged. The default location is
  unchanged (`--resume` and `--attach` rely on it). `--help` for
  `--submit-only` and `-o` and `docs/cli/sim.md` ("Sibling requests in one
  directory") now say how to submit and attach sibling requests
  concurrently: a distinct `-o` per request, the same `-o` on its
  `--attach`, or `--batch-set`, which gives every member its own directory.

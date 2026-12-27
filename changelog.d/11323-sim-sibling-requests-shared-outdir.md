- **`klt sim` names the remedy when sibling requests contend for one default
  outdir** (#11323). Every request in a directory defaults to the same
  `.klt/sim`, which one run owns at a time and in which one batch job's
  receipt lives, so a second `--submit-only` from that directory -- each
  holds the directory through its `--wait-for-capacity` wait -- was refused
  with a bare `output directory '...' is owned by another run (pid ...);
  wait for it to finish and retry`. When a run that starts new work is refused
  on that default, the message now ends with `or, when starting a different request,
  pass a distinct -o/--outdir (every request in one directory defaults to the
  same .klt/sim; --attach takes the same -o)`. A `commands` request (no
  `--attach`) omits the attach clause, and a `--plot` run is also told to use
  a plot directory of its own outside `.klt/sim`. A `--resume`,
  `options.resume`, `--attach` or deck submit rerun keeps the plain message:
  it continues work recorded in that directory, and a new `-o` could launch it
  twice. So does a run refused on a directory it chose with `-o`, or on an
  ancestor or descendant of another run's.
  `error.code` stays `outdir_locked`, and the `pex`, `sta` and
  `place-and-route` messages are unchanged. The default location is
  unchanged (`--resume` and `--attach` rely on it). `--help` for
  `--submit-only` and `-o` and `docs/cli/sim.md` ("Sibling requests in one
  directory") now say how to submit and attach sibling requests
  concurrently: a distinct `-o` per request, the same `-o` on its
  `--attach`, or `--batch-set`, which gives every member its own directory.

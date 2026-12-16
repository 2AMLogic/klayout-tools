- **A `klt sim` deck list that generates a `.spiceinit` warns when it
  replaces the host's `~/.spiceinit`** (#9950, a stderr warning only — no
  report field changes). Since #9908 a deck pool that shares its host writes
  `set num_threads=1` into each pending unit's directory, and a
  run-directory `.spiceinit` replaces (does not merge with) `$HOME/.spiceinit`;
  the corner path warned about that substitution, the deck path did not. The
  deck path now emits the same `klt: warning:` line, once, on the host that
  runs the units — the client on `local-parallel`, the worker on
  `remote`/`batch` — whenever it generated an init (the thread pin or
  declared `options.ngspice_init` lines) for a pending deck and an ambient
  init file is there to displace. Fully resumed deck runs are silent, as
  are launches without a generated init or without a host `~/.spiceinit`.

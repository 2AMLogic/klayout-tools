- **A local `klt sim` deck-list run exports the `$PDK_ROOT` that `models.pdk`
  names** (#11826). A `decks` request whose deck loaded models as
  `.lib "$PDK_ROOT/<variant>/..." <section>` ran on `batch` but failed on
  `--backend local` / `local-parallel` when `$PDK_ROOT` was unset, and loaded
  another store's file when it named one. The host that runs the units now
  resolves `models.pdk` / `models.pdk_root` as a corner request does and uses
  that root for the directives klt expands, the files `--resume` hashes and
  ngspice's environment. A request without `models.pdk`, or whose `models.pdk`
  resolves to no install, sees the environment unchanged. As for a corner
  request, a `$PDK_ROOT` that does not hold `models.pdk` gives way to another
  install on the host that does. A recorded unit whose PDK file differs under
  the pinned root re-runs once on `--resume`.

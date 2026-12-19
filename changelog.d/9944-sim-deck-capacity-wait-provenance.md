- **`klt sim` deck-list reports record their capacity wait, and the `sg13g2`
  staging example names a variant the fleet ships** (#9944, additive — no
  `schema_version` bump). A `mode: "decks"` batch report now carries
  `environment.remote.capacity_wait`, `{requested_s, source, waited_s,
  attempts}`, the object a corner-sweep report has carried since #9729, so a
  harness that transports its own decks can confirm from the report that its
  `--wait-for-capacity` applied instead of only recording what it asked for.
  It is on the report of the one job the client launched, whichever way the
  job ended (done, failed or poll timeout), and on each
  `environment.remote.shards[]` entry of a split run for the slice this
  client launched; `source` is `flag`, `request`, `env` or `default` by the
  same precedence as a corner report, a flag passed on the command line
  included. A report collected with `--attach` omits the key, as a corner
  report does, and so does a shard that never launched. Existing fields are
  unchanged. In `docs/cli/sim.md`, "Staging the request's model inputs"
  spelled `models.pdk` as the PDK's short name, `sg13g2`, in a `batch`
  request that the batch pointer refuses before any upload (`sg13g2` is a
  published family but not a shipped variant); the example now uses
  `ihp-sg13g2` and says beside it that on `batch` the value is the variant
  directory the fleet image carries, where the carried list comes from (a
  `--dry-run` of the request is refused the same way and names it), and the
  family-check note links to it.

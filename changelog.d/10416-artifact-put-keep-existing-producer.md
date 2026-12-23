- **`klt artifact put --keep-existing-producer` leaves the entries a manifest
  already holds as they are, and a merge now reports what it changed**
  (#10416). `put --manifest` replaces an entry that has the `sha256` and
  `name` of a file it puts, so a resumed run from a later commit or another
  `klt` version rewrote `producer.version` and `producer.commit` on every
  entry it put again: a manifest kept append-only in git showed all its old
  pins as modified, although no `sha256`, `size`, `uri` or `name` had moved.
  With `--keep-existing-producer` such an entry is left exactly as it is, in
  its position, and only new entries are appended; the same bytes under a new
  name are still a new entry. The flag needs `--manifest` (exit `2` without
  one, before the broker is asked anything). Replacement stays the default,
  so a `put` without the flag writes the manifest it wrote before. Every run
  with `--manifest` now reports the merge: the `--format json` payload gains
  the additive `merge: {appended, restamped}` (`null` without `--manifest`),
  where `restamped` counts the existing entries whose `producer` actually
  changed, and the text output's last line becomes
  `manifest: PATH (N appended, M re-stamped)`. The payload's `entries` are
  now the entries as the manifest holds them, so a kept entry is listed as
  stored, not as this run would have stamped it; `objects[].uploaded` is
  unchanged.

- **`klt gen-compose` rejects a mistyped key on a `ports_from_labels` `names[]` object instead of
  silently ignoring it** (#9538, 2026-12-09). The `ports_from_labels` object already refused an
  unknown field, but an object entry in its `names[]` array was read for only `name` and `access`
  and never checked, so a typo such as `{"name": "P", "acess": {"up_to": "metal3"}}` composed
  successfully while the per-name `access` it meant to carry was dropped: the port fell back to
  the shared `access`, or to its label position, and nothing named the stray key. Such an entry is
  now an application error (exit 1) reading
  `blocks[0].cell.ports_from_labels.names[0] has unknown field(s): acess`, the same wording the
  enclosing object uses; several unknown keys are listed sorted. Label strings and correctly
  spelled `name`/`access` entries parse exactly as before. A request that already carries a stray
  key on a `names[]` object, and was silently tolerating it, now fails: remove the key or correct
  its spelling.

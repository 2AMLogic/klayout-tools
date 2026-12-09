- **`klt gen-compose` and `klt route` reject a stray key on a layer object instead of silently
  ignoring it** (#9544, 2026-12-09). A `{layer, datatype}` object -- an entry of
  `ports_from_labels.layers[]`, an entry of `access.keepout_layers[]`, or a route position pin's
  `layer` -- was read for its two integers and never checked, so an extra key beside them was
  dropped without a word while every enclosing object already refused an unknown field. Such an
  object is now an application error (exit 1) reading
  `blocks[0].cell.ports_from_labels.layers[0] has unknown field(s): bogus`, the same wording the
  enclosing objects use; several unknown keys are listed sorted. A correctly spelled pair parses
  exactly as before, and a missing or non-integer `layer`/`datatype` keeps its existing message.
  A request that already carries a stray key on a layer object, and was silently tolerating it,
  now fails: remove the key or correct its spelling.

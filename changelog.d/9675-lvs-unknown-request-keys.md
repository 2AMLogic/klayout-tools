- **LVS rejects unknown request fields** (#9675). A request with an unknown
  field at the top level or directly inside `layout`, `reference`, `options`,
  or `hints` now exits 1 and lists the unknown and known fields. Requests
  that relied on surplus keys being ignored must remove or correct them.

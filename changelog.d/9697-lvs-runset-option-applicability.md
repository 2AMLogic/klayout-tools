- **`klt lvs` refuses the `klayout-runset`-only options on other engines** (#9697, 2026-12-10).
  `options.runset_timeout_s`, `options.klayout_binary` and
  `options.abstract_cell_name_binding` have a reader only under
  `engine: "klayout-runset"`. Under `engine: "klayout"` (explicit or the
  default) or `"netgen"` they were accepted and ignored, so a request such as
  `options.klayout_binary: "/nope"` returned the unoptioned `match`. Each is now
  an application error (exit 1, `options.<key> is not supported by engine
  '<engine>'`) decided by key presence before any extraction or compare, so
  `abstract_cell_name_binding: false` is refused too. A request that sets one
  of these on a non-runset engine now fails where it used to run; drop the key
  or switch to `engine: "klayout-runset"`. Runset requests and the shared
  `options.power_connectivity` are unchanged.

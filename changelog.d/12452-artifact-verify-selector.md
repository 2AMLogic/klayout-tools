- **`klt artifact verify MANIFEST#SELECTOR` checks one stored entry against
  the broker** (#12452). `MANIFEST#SELECTOR` (an entry's `sha256` or `name`,
  as for `get`) was accepted by `verify` only with `--local`, so a consumer
  that needed store-side confirmation of one object out of a manifest listing
  many had to download and re-hash every other entry as well, and an unrelated
  missing object made the run exit `3` although the entry it needed was `ok`.
  Broker-backed `verify` now takes the selector with the same semantics as the
  local mode: exactly that entry is stat'ed, fetched and re-hashed -- no
  request at all for the other entries, present or missing -- and the report
  describes it alone (`manifest` is the path without the selector, one result
  in `entries`, `entry_count: 1`, the text line and the stderr heartbeat count
  it alone). The exit code is that entry's: `0` if it is `ok`, `3` with its
  per-entry verdict (`missing`, `size_mismatch`, `hash_mismatch`,
  `key_mismatch`) otherwise. The manifest is still validated as a whole
  first, a malformed entry anywhere is still `invalid_manifest`, a selector
  matching no entry or entries of different digests is `entry_not_found`
  before any broker request, and a broker refusal is still exit `1`. Plain
  `verify MANIFEST`, `verify --local`, the standalone
  `python artifact_verify.py MANIFEST` (whole manifest) and every existing
  JSON field are unchanged.

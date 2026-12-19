- **`klt sim --check` no longer accepts a PDK-root include on one shard's stamp
  when the fleet's workers disagree** (#9474): under sharding, `fleet[]`
  members that each recorded a PDK revision stamp used to be accepted on the
  first member's stamp even when a later member's differed, so a report whose
  shards ran against different PDK trees could read `status: "match"` /
  `diagnosis: "intact"`. The stamp is now taken only when every member's stamp
  is equal; otherwise none is, and the `pdk_root` entry stays `indeterminate`
  (`drifted`, exit `3`) with no `pdk_stamp` member and no `accepted_by`. The
  submitter's `provenance.pdk` does not stand in for the disagreement, and the
  `skipped[]` reason says the workers disagree and lists each stamp with the
  member that recorded it instead of "no PDK revision stamp". A single-worker
  report, a fleet whose members all agree, and a fleet with a member that
  recorded no stamp (which falls back to `provenance.pdk`) behave as before.
  No field is added; only the `skipped[]` reason text is new.

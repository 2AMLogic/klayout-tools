- Deck-list batch reports now record client submit, launch, terminal status
  and collection times for each job (#10521). Read them in `environment.remote`
  for one job or `environment.remote.shards[i].remote` for a split run.
  Unobserved phases are `null`, including submit and launch on attach.

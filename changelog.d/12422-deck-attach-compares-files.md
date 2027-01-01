- **`klt sim --attach` now refuses a deck-list job when local files differ
  from the submitted files** (#12422). Previously a matching deck id could
  return an old `pass` after a deck, declared input or staged include changed.
  The `attach_request_mismatch` error names the decks, files and jobs involved
  and explains how to restore the submitted files. The output directory and
  shard map stay untouched, including with `--collect-partial`. A job-id
  attach works with or without a receipt and checks only the decks selected
  with `--attach-deck`. If the upload is incomplete, the check uses report
  hashes and verified completion records, including those of a job killed at
  its ceiling. Units with insufficient evidence carry an
  `attach_files_not_compared` warning. A job-id attach still accepts changed
  request settings. Files the worker reads in place are outside this check.

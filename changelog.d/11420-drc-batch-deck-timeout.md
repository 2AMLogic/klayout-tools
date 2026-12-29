- **Batch DRC now derives the default KLayout deck timeout from the job budget** (#11420).
  With `klt drc --backend batch` and engine `klayout` or `both`, each KLayout
  subprocess gets 90% of `--batch-timeout-s` when the deck timeout is omitted
  (2700 seconds with the default batch budget). The batch budget covers all
  subprocesses together. Local runs still default to 300 seconds.
  `klt drc request.json --timeout-s 300` now fails because the document and
  flag both specify inputs. To request 300 seconds, set `"timeout_s": 300` in
  the document. For `--list-rules`, omit `--timeout-s` entirely.

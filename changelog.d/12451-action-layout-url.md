- **Verify a public layout in the GitHub Action** (#12451). Supply
  `layout-url` and `layout-sha256` to check a plain or gzipped GDSII/OASIS
  release asset against the uncompressed bytes before running any verbs.
  The summary and artifacts now contain only files written by the current run,
  so a reused `output-dir` cannot add earlier reports or images.

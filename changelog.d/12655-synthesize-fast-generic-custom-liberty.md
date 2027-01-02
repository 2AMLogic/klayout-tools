- **`klt synthesize` can run fast generic ABC mapping before a custom Liberty
  script** (#12655). Set `synthesis.abc_fast` to `true` alongside
  `synthesis.abc_script`. The Liberty pass uses the file unchanged, and the
  report records both passes and the script SHA-256 for verification and replay.

- When `klt artifact get REF -o OUT` cannot write `OUT`, it exits with status
  `1` and reports `write_failed` on stderr, as `get --all` already does,
  instead of ending in a Python traceback (#10453). This covers a directory
  that cannot be created or written to and, with `--force`, a directory where
  `OUT` goes. The message names `OUT` and the OS reason, no temporary file is
  left behind, and an existing `OUT` is left as it was. `-o -` is unchanged.

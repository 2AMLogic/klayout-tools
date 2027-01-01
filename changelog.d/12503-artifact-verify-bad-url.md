- **`klt artifact verify` and the standalone verifier report `bad_url` for
  malformed broker and presigned download URLs** (#12503). Invalid ports,
  unmatched IPv6 brackets and spaces in a host now produce a diagnostic on
  stderr without a traceback or URL data. Both verifiers exit `1` and leave
  stdout empty.

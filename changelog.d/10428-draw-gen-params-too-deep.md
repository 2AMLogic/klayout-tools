- **`klt draw` and `klt gen` report a `--params` document that is nested too deeply through the error envelope** (#10428).
  A `--params` file or inline JSON value nested deeper than Python's JSON
  decoder will recurse previously ended in a `RecursionError` traceback. With
  `--format json`, each verb now writes one error envelope on stderr, leaves
  stdout empty and exits with status 1, as for any other unparseable params.
  The nesting limit is the interpreter's own and is unchanged.

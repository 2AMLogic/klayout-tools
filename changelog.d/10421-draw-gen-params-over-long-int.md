- **`klt draw` and `klt gen` report an over-long integer in `--params` through the error envelope** (#10421).
  A `--params` file or inline JSON object holding an integer literal longer
  than Python's integer-conversion limit (4300 digits by default) previously
  ended in a `ValueError` traceback. With `--format json`, each verb now
  writes one error envelope on stderr, leaves stdout empty and exits with
  status 1, as for any other unparseable params. The limit is unchanged: a
  literal exactly at it still loads.

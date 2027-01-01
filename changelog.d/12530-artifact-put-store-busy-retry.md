- **`klt artifact put` retries a presigned PUT the store answers with a 503
  or a 500** (#12530). One `503 SlowDown` on one upload, the store's own
  rate-limit answer, ended a whole put at once with `transfer_failed`, so a
  caller that publishes evidence after a remote run lost the run's record to
  one throttled request. A `503` (`SlowDown`, `ServiceUnavailable`) or a `500`
  (`InternalError`) is now sent again to the same presigned URL, the file whole
  from its first byte, with no second presign. The status alone decides, so a
  `503` whose error body cannot be read is retried too. These retries share
  the 3 attempts and the jittered backoff (up to 1 s, then up to 4 s) that a
  presigned URL already had for transport failures: a dropped connection
  followed by two `503`s is three PUTs. When the last attempt is still answered
  `500` or `503`, `put` exits `1` as before and its `--format json` error gains
  the additive `attempts: 3` beside `http_status`, `store_code`,
  `store_request_id`, `name`, `key` and `sha256`. Every other status is still
  final at once, only a `403` on the first wire PUT is presigned again (a
  `503` followed by a `403` is two PUTs and one presign), and a `GET` is still
  attempted once.

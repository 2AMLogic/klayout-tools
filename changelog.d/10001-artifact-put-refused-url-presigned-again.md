- **`klt artifact put` presigns a refused upload URL again once, and a
  rejection names the object it was for** (#10001). One 403 on one presigned
  PUT ended a whole put — often dozens of files — with an error that named no
  object, so the caller could not tell a bad key from a one-off bad presign.
  A 403 on an upload's first attempt now earns one fresh presigned URL for
  the same object and one more PUT, with no backoff; the object is named by
  its sha256, so that stores the same bytes. A 403 the second time, any other
  non-200 answer and a transfer failure after its retries are final, as
  before. A rejection from `put` now begins `NAME (key KEY, sha256 SHA): `
  and its `--format json` error gains the additive `name`, `key` and
  `sha256`; every store rejection, a refused `GET` included, gains
  `store_request_id`, the store's request id when its error body carries a
  plain token of at most 128 characters and `null` otherwise (the body is
  never shown, since it can echo the signed request). A `GET` and the
  stop-at-first-failure semantics are unchanged.

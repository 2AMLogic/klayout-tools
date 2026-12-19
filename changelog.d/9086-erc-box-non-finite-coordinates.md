- **`klt erc` refuses a non-finite coordinate in a spec box** (issue #9086):
  `ties[].tap_boxes`, `ties[].well_boxes`, `ties[].isolation_boxes`,
  `ties[].well_requires_boxes`, `ties[].well_excludes_boxes`,
  `nets[].unlabelled_allowed_boxes`, `floating_gate_allowed[].box` and
  `ties[].anchor.box` (#9067) share one `[left, bottom, right, top]` parser,
  and it checked each coordinate with `is_number` before converting it with
  `float()`. `NaN`, `Infinity`
  and `1e400` — which Python's `json` reads from the bare `NaN`/`Infinity`
  tokens a spec file may carry — were therefore accepted: `NaN` passes the
  `left >= right` inverted-extent check because every comparison with it is
  false, so a box that asserted nothing validated as `status: "valid"`, and
  `Infinity` passed whenever it sat on the far side of the box. An integer
  literal too large for a `float` (a 401-digit `10**400`) escaped as an
  uncaught `OverflowError` traceback instead of the JSON error envelope.
  Every coordinate now goes through `is_finite_number`, so each of the five
  is an `ErcError` naming the caller's own key path
  (`ties[0].tap_boxes[1]`, `nets[0].unlabelled_allowed_boxes[1]`, ...) and
  reading "must be a 4-number [left, bottom, right, top] array of finite
  numbers". **`schema_version` unchanged:** no success payload field
  changes. Finite coordinates are unaffected, however large (`1e300` still
  validates); the wording shared with the existing wrong-length/`bool`
  refusal gains the words "of finite numbers".

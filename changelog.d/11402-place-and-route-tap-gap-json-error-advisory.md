- **`klt place-and-route --format json` carries the tap-cell gap advisory
  on a `DPL-0701` place failure** (#11402). The pre-flight of #10883 writes
  its warning to stderr before the first stage, but under `--format json` a
  failed run drops every stderr line in favour of the error envelope
  (#6935), so a caller parsing that one document saw
  `NegotiationLegalizer did not fully converge` and nothing naming the
  cause. The envelope's `error` now also carries `tap_gap_risk` when the
  pre-flight flagged the request and the `place` or `cts` stage fails with
  `DPL-0701`: the `warnings[]` string as `message`, the tap pitch, distance
  and gap, every selectable over-wide master by full name with its width,
  and `dont_use`, the names to append to `request.library.dont_use`. It is
  reported as a risk detected for the request, not as the cause; `stage`,
  `placement.remaining_violation_count` and the invocation record in
  `message` are unchanged, and the key is absent when the pre-flight found
  nothing. Text output and completed JSON runs are unchanged. See "Masters
  wider than the tap-cell gap" in `docs/cli/place-and-route.md`.

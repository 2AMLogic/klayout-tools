- **`klt signoff --attest 9` now names every `pins` key it does not interpret**
  (#9694): only `pins.pdk` and `pins.tools` are read, so `pins.exceptions[]`
  (or a misspelled key) used to leave no trace beside a green `[PASS] pin ...`
  block. Each other key now emits exactly one additive check,
  `{"check": "pin", "role": "unrecognized", "key": "<name>", "passed": true,
  "ignored": true}`, sorted by key, rendered as
  `[NOTE] pin exceptions: not interpreted by klt` and never failing the
  attestation. The text line shows the key as one ASCII line (a non-ASCII or
  control character prints as an escape, so an ASCII stdout still exits 0);
  the JSON `key` keeps the original string. The value is not echoed; no
  `schema_version` bump. Inventories
  with only `pdk`/`tools` produce an unchanged envelope; an envelope committed
  earlier from an inventory with an extra key reports `drifted` on `--check`
  (the whole-list `attestation.checks` entry) until re-attested. Validating
  `exceptions[]` or comparing pins with cited evidence is out of scope.

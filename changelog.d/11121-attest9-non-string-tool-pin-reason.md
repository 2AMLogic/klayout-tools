- **`klt signoff --attest 9` says which tool pin is not a string** (#11121).
  A `pins.tools.<tool>` value, literal or resolved from a `{"from", "key"}`
  reference, that is a number or another non-string still fails the `tools`
  pin, now with an additive `reason` naming each tool and the type found
  instead of reading as `missing`.

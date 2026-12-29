- **`klt yield` count entries accept an integer `seed` up to `2^64 - 1`**
  (#11110). The `seed` of an operating point in a count entry was typed
  `integer | string` from its first release (0.10.8), but an integer above the
  signed 64-bit maximum (`9223372036854775807`) -- where an unsigned 64-bit seed
  derived from a hash often lands -- was refused with `invalid yield request
  JSON: data did not match any variant of untagged enum Seed`. The whole range
  `-2^63` to `2^64 - 1` is now accepted, and the report echoes the seed as that
  exact integer, not a string or a rounded float. Negative and string seeds are
  unchanged; a larger value is still refused as an integer and must be passed
  as a string.

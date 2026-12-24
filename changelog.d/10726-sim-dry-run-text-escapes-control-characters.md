- `klt sim --dry-run --format text` now displays control characters as
  visible escapes in its unit, `stage:` and `warning:` rows, so request text
  such as a deck ID or an unknown key cannot forge a report line. JSON
  reports preserve the original values. (#10726)

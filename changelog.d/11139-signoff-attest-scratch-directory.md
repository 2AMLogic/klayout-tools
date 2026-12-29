- **`klt signoff --attest` gives a declared command a new scratch directory**
  (#11139): the literal token `{klt_scratch}` in `cold_start.argv` or
  `checks[].argv` (also under `--record-run`) is replaced at launch with an
  empty directory outside the repository, removed afterwards, so a program that
  requires its output directory not to exist passes both at mint and under
  `--check`. The envelope and the reuse ledger keep the token unexpanded.

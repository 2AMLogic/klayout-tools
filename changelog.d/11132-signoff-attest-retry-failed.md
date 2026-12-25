- **`klt signoff --attest --retry-failed` resumes a failed attestation**
  (#11132). With `$KLT_SIGNOFF_ATTEST_LEDGER` set from the first attempt, only
  the commands that failed run again. A recorded pass is carried when the
  checkout, command and klt build are unchanged, and the envelope records it as
  `carried` with the time its result was recorded.

- **Docs: `klt signoff --check` does not verify that cited evidence files are
  unchanged** (#11151). The `--check` section now says that editing a cited
  envelope can still read `match`, names the `evidence_file` basis that does
  hash the file's bytes, and gives a `sha256sum -c` checksum list for
  consumers who need the bytes gated.

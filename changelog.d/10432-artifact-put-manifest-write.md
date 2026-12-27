- When `klt artifact put --manifest` cannot write the manifest, it exits with
  status `1` and reports `write_failed` on stderr in JSON mode (#10432).
  The files are already stored. Once the manifest is writable, rerun the
  command to record them without uploading them again.

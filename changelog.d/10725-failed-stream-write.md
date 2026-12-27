- **A layout write that fails partway no longer damages the output file** (#10725).
  KLayout refuses some geometry only after it has opened the output, such as an
  odd path width in OASIS or a layer number above 65535 in GDS2. `klt draw`,
  `klt cut`, `klt clip`, `klt fill`, `klt gen-compose` and every other verb that
  uses the shared stream writer then exited 1 having replaced the file with a
  truncated one, and an in-place `klt clip` or `klt draw` lost its input. They
  now write to a temporary directory beside the output and move the finished
  stream into place, so a failed write leaves an existing file unchanged and
  creates no new one. Some disk-full and file-size-limit errors that KLayout
  reports nowhere used to exit 0 with the old file still in place. They now
  exit 1. Successful output is byte-identical to before. Magic (`.mag`) output
  is not protected: KLayout writes one file per cell beside the output, so it
  still writes them in place. `-o /dev/stdout` is now refused with exit 1. On
  Linux it used to exit 0 with the layout on stderr.

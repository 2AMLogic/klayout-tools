- **The installed OpenROAD Docker wrapper mounts a symlinked `$TMPDIR` at its
  resolved path too** (issue #12430). The wrapper used to expose such a
  directory under the link name only, so a temporary file whose path the
  caller had resolved (`realpath`, Python's `Path.resolve()`) was missing in
  the container and failed with `cannot open`. The same writable directory
  is now mounted at both absolute paths, without listing files in
  `KLT_OPENROAD_INPUT_FILES` and without exposing its parent. A listed file
  under the resolved path keeps that write access instead of getting a
  read-only bind. `HOME` in the container is still the caller's `$TMPDIR`,
  and a `$TMPDIR` with no symlink in it, or an unset one, is mounted as
  before. A resolved path containing a `:` is left unmounted, since
  `docker run -v` cannot express it. The checks that skip a duplicate mount
  now compare paths as Docker cleans them, so `TMPDIR=//tmp` and a
  `KLT_CACHE_DIR` spelled with an inner `//` or `/./` no longer fail with
  `Duplicate mount point`. Regenerate the wrapper with `scripts/install-openroad-docker.sh`.

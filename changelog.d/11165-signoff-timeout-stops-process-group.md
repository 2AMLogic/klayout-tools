- **A timed-out `klt signoff` command no longer leaves processes running**
  (#11165). A declared command (`--attest`, `--record-run` and command-backed
  `--manifest` evidence) now runs in its own session. On timeout, and on
  SIGINT, SIGTERM or SIGHUP to `klt`, its whole process group gets SIGTERM
  (SIGINT first for Ctrl-C), then SIGKILL, 5 seconds apart. The command
  therefore has no controlling terminal. See `docs/cli/signoff.md`.

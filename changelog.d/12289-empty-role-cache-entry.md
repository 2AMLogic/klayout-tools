- **An empty AWS role credential cache file is named** (#12289). Batch commands
  that failed with only a 40-character hex key now name the empty
  `~/.aws/cli/cache/<key>.json` file and say to move it aside and retry with the
  same profile. The failure is not retried and launches nothing.

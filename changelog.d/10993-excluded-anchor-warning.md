- **`klt` says when it withholds an output path because the request's
  directory is git-ignored** (#10993). A request-anchored run whose anchor
  directory the repository excludes (`.gitignore` has `build/`, and the
  request lives there) still reports every output as
  `{"path": null, "scope": "external"}`, and now prints one
  `klt: warning:` line on stderr naming the directory and saying where the
  files were written. Stdout JSON, exit codes and every `{path, scope}`
  value are unchanged.

- **`klt place-and-route --check --rerun` no longer reports drift when macro
  Liberty files only moved** (#12660). `macros[].lib` is compared by file name
  per corner instead of by absolute path. Reports now carry
  `macros[].lib_content_hashes`, the digest of each declared file, so a file
  edited under the same name is drift that names the macro and the corner. A
  report without the digests is still compared by file name only.
- **`klt place-and-route` refuses a macro Liberty file that changes during the
  run or cannot be read** (#12660). Both are errors, so the recorded digests
  are of what the engine read. An unreadable file fails the request even for a
  corner the run does not read. `--resume` now reruns `route` when the macro
  Liberty file of a swept corner changed.

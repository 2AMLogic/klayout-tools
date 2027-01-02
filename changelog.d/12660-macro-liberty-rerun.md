- **`klt place-and-route --check --rerun` no longer reports drift when macro
  Liberty files only moved** (#12660). `macros[].lib` is compared by file name
  per corner instead of by absolute path. Reports now carry
  `macros[].lib_content_hashes`, the digest of each declared file, so a file
  edited under the same name is drift that names the macro and the corner. A
  report without the digests is still compared by file name only.

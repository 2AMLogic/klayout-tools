- **`klt sta` takes switching activity from a VCD or SAIF file** (#12032): the
  new `constraints.power_activity_file` (`{"path", "scope"}`) annotates the
  design net by net, including internal nets recorded only by their net name,
  at the request's clock period. `power_basis.activity_file` reports the file,
  any clock-period mismatch and how many design nets were annotated; a file
  that annotates none is an error. `klt sta --check` re-hashes the file.

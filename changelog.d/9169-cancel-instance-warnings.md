- `klt sim --cancel` lists instances the fleet could not terminate in the optional
  JSON field `unterminated_instances`. Text output prints the `--list-jobs` command
  that checks them, repeating the request file given to `--cancel` so it queries the
  same fleet (#9169).

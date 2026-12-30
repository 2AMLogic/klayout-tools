- **`klt gen-compose` rejects unknown `request.options` keys** (#12004). A
  misspelt key such as `output_path` was silently dropped, so the composed
  stream went to the default `<cell_name>.gds` in the current directory. It is
  now an application error (exit 1) naming every unknown key and the allowed
  ones (`boundary`, `cell_name`, `check_placement`, `compact`, `output`),
  raised before anything is written, including under `options.compact` and
  `routing.suggest_layers`. `options._comment` is still accepted and ignored.
  A request that carried any other key there now fails; remove the key.

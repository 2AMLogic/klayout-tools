- **`klt signoff --bound-by PATH...` names the inventories that bind a file,
  before it is edited** (issue #10832, new read-only mode — no existing JSON
  shape changes): `--attest` binds the files an inventory names, and nothing
  mapped a file back to the inventories that bind it, so the cost of editing
  a bound member first appeared when a `--check` went red. The new mode is
  the reverse lookup over the git-tracked inventories of the checkout: for
  each repository-relative path it lists every inventory that binds it with
  its path, T1 item, the list naming the file (`sources`,
  `derived[].path`, `inputs`, `report`, `citations`, `external_records`,
  `testbenches`, `testbenches[].sources`, `testbenches[].depends_on`,
  `hygiene`, or `inventory` for the inventory file itself) and the entry's
  mode (`content`, `presence`, or `yaml` with its
  `select`). A `{"glob": ...}` entry matches by pattern, so a member that is
  deleted or not yet tracked is found; several paths can be given in one
  call (`git diff --name-only --no-renames -z` is a natural feed for a hook); a path bound by
  nothing says so and exits `0`. `--format json` emits one record per
  `(path, inventory)` pair, and `not_tracked[]` lists the unbound paths git
  does not track. Inventories are found under any file name, and from the
  index when absent from the working tree, including ones marked
  `--skip-worktree`, `--assume-unchanged` or unmerged. A member an inventory
  lists in another case or Unicode form (as a macOS disk accepts) is reported
  with `spelled_as`. An inventory the query cannot read is named in
  `unreadable[]` instead of being skipped, so a merge-conflicted or
  truncated inventory never reads as *bound by nothing*, even one cut short
  before it names its `kind`. Item-9 `pins`
  `{"from", "key"}` references and pinned Git sources are not reported: the
  first binds a selected value rather than the file, the second is read from
  its commit. Mutually exclusive with every other mode flag (exit `2`).

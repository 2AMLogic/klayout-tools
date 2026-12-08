- **Truncated GitHub Release notes say where the cut fragments live** (#8322):
  `release_notes.py` caps a release body at `--max-chars` (default 120,000)
  and, when it cuts, appends a truncation note. The note sent readers to
  `CHANGELOG.md` for the dropped content, but since fragments stopped being
  folded in (issue #5005) the `changelog.d/` entries it appends after the
  section exist only as files -- and they are the tail that gets cut, so a
  release whose notes overflow the cap lost nearly all of them behind a note
  pointing somewhere they are not. The truncation note now also links the
  tag's `changelog.d/` tree
  (`https://github.com/<repo>/tree/vX.Y.Z/changelog.d`, shaped by `--repo`),
  and the cap is sized by the note actually appended rather than the old
  constant, so the result still fits. A note built without fragments
  (`--no-fragments`, or outside a git repository) keeps the original wording,
  and nothing changes when the note is not truncated.

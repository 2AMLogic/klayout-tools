- **A failed automated release is reported instead of going red unnoticed**
  (#6911, 2026-11-21): a failed `release.yml` job (`bump`, `publish-bump` or
  `tag`) files or refreshes one open "Automated release blocked" issue with the
  failed step, the diagnostic tail of its log and the run URL, using the
  workflow's own token so the report works whatever credential the failed job
  lacked; the tag job's report also says whether the tag was already pushed
  (re-running dispatches `publish.yml` only) or the push did not complete. All
  reporters find the open issue by its shared title prefix, so a later failure
  refreshes the same issue rather than filing another.

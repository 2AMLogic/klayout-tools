- **The automated release finds an open release PR wherever it sits in the
  open-PR list.** `release.yml`'s "Is a release PR already open?" step read
  only the first 30 open PRs: with `release/v0.10.0` open further down it
  counted none, and went on to build the branch a second time. It now counts
  through `scripts/release_ci.py count-release-prs`, which reads every page,
  and a listing that fails on any page stops the job before a branch is
  prepared instead of counting as zero (#8416).

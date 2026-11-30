- New `scripts/fetch-librelane-corpora.sh` fetches the LibreLane public test
  corpora (`librelane-ci-designs`, `librelane-step-unit-tests`,
  `librelane-metrics`) at the commits pinned in
  `scripts/librelane-corpora-pins.env` into the gitignored
  `.cache/librelane-corpora/` (idempotent, fails closed, never commits or
  redistributes them), and `tests/helpers/librelane_corpus.py` lets a test
  skip with a specific reason when that cache is absent while refusing a
  cache at the wrong commit (the marker and the checkout's real `HEAD` must
  both equal the pin). `docs/design/librelane-corpora.md` inventories
  each corpus: URL, pin, licence, size, PDKs and which `klt` checks apply
  (#8207).

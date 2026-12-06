- **`klt artifact put` retries an upload that fails in transit, and
  `--name-prefix` stores many files under chosen names in one run** (#9047).
  A presigned PUT that stalled waited out the whole transfer timeout (600 s)
  and then failed with `transfer_failed` and exit `1`, on an object that was
  not wrong: the same bytes went in on the next run. A PUT that fails at the
  transport level is now tried again on a fresh connection, the file rewound
  to its first byte, up to 3 attempts in all, sleeping a jittered time of at
  most 1 s before the second attempt and 4 s before the third. Nothing else
  is retried: a non-200 answer from the store is raised at once as before, a
  `GET` is still attempted once, and with several files the run still stops at
  the first file that fails. When the attempts run out the error is the same
  `transfer_failed` (exit `1`); its `--format json` envelope gains the
  additive `attempts: 3`, which a store rejection does not carry.
  `--name NAME` names one file only, so a manifest whose entries had to be
  named `<collection>/<id>/corners/<name>.log` took one `put`, and one
  interpreter start, per object. `klt artifact put FILE...
  --name-prefix PREFIX [--name-root DIR]` stores every file in one run and
  names each `PREFIX/<path relative to DIR>` (`DIR` defaults to the current
  directory; both paths are resolved first, so a symlink is followed). Before
  the broker is asked anything it exits `2` when a file lies outside `DIR`,
  when two files would get one name, when `--name-prefix` is given with
  `--name`, or when `--name-root` is given without `--name-prefix`; nothing is
  uploaded and the manifest is not touched. It is the writer-side twin of `get
  --all` (#9017). A `put` without the new flags behaves exactly as before.

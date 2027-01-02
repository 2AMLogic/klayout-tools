# Launch service contract fixtures

The schemas and example documents the `batch-service` backend of `klt sim`
is written against: the client-facing half of the batch fleet's launch
service contract (its configuration, request, error and cancel documents,
and the golden cases for the hold arithmetic). The source revision is
`0fd9b034e6` of the Stage 1 contract.

- `schema/` holds the JSON Schemas, unchanged.
- `fixtures/` holds the example documents, with identifying values replaced
  by placeholders: the repository is `example-org/example-oscillator`, the
  seat is `sim-example-1-codex`, job IDs are made
  up, the pool is `example-pool`, the store host is
  `s3.example.invalid`, and the monthly limit and month-to-date totals are
  made-up figures that keep the documents consistent with one another. Shape
  rates and the hold cases are unchanged, because the hold arithmetic is
  checked against them.

Only the documents a submitting client sees are vendored. The launcher-side
and accounting documents of the same contract are not part of this package's
surface and are left out.

The tests that read these files:

- `tests/test_sim_batch_estimate.py` holds the client's hold equal to the
  service's for every case in `fixtures/hold-cases.json`, validates every
  fixture against its schema, and scans this directory for values that must
  not be published.
- `tests/helpers/spot_launch_fake.py` serves them from a local fake service
  for the end-to-end tests in `tests/test_sim_batch_service*.py`.

To refresh: copy the same files from the contract at the new revision, apply
the same placeholder substitutions, and run those tests. A changed schema or
hold case that fails them is a contract change the client has to follow.

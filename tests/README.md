# `tests/`

The `klt` CLI's `pytest` suite — one `test_<verb>.py` per `src/klayout_tools/<verb>.py`
module (plus a handful of cross-cutting files: `test_cli.py`, `test_output.py`,
`test_error_paths.py`, `test_provenance.py`). Run it with:

```bash
uv sync --locked --extra dev    # once, to create/refresh .venv
uv run --extra dev pytest       # the whole suite
uv run --extra dev pytest tests/test_drc.py -k some_case   # one file/case
```

`.github/workflows/ci.yml` runs `ruff check` plus this suite on Python 3.10
and 3.12 for every PR, and on 3.10–3.14 in the merge queue and once a day on
`main` — see the root
[`README.md`](../README.md#development) for the full local dev-loop
(`npm run check:ci` runs the same lint+test gate CI does).

## Layout

```
tests/
  test_<verb>.py       # one file per src/klayout_tools/<verb>.py module
  helpers/              # shared test-only doubles/fixtures (not shipped) -- see its docstring
  corpus/                # checked-in open-PDK GDS + golden JSON fixtures. See its README.
  golden_deck/            # golden DRC/LVS deck-derived fixtures (per-PDK). See its README.
  golden_metrics/         # golden scalar-metric baselines (device/cell/violation counts). See its README.
```

- **`helpers/`** — shared test-only doubles (`subprocess_fakes.fake_completed`,
  `cocotb_fakes.FakeCocotbRunner`, `fake_aws.FakeAws`,
  `fake_s3_batch.FakeS3BatchRunner`,
  `metrics_regression`'s tolerance-based scalar comparator), extracted from
  near-identical definitions that had drifted across multiple test files.
  Nothing here is importable from the installed `klt` distribution. It also
  holds the **external-oracle drivers** — `magic_oracle` (`klt drc` /
  `klt extract` vs. magic) and `fastcap_oracle` (`klt mom`'s capacitance
  matrix vs. FastCap 2.0) — which drive a real, independently implemented
  tool rather than a double. Their test modules are *real-binary-gated*: they
  skip with a specific reason when the tool is not installed, so absence
  never fails CI. See `docs/design/magic-oracle.md` and
  `docs/design/fastcap-oracle.md` for each pairing's methodology.
- **`corpus/`, `golden_deck/`, `golden_metrics/`** each hold checked-in
  fixture data plus a `generate_golden*.py` regeneration script; see each
  directory's own README for provenance, licensing, and how to regenerate
  its fixtures after a legitimate behavior change. `corpus/` also nests
  per-crate benchmark corpora (`statime/`, `techmap/`,
  `synth_e2e_validation/`, `place_and_route/`), each with its own
  `regenerate.sh` and (except `place_and_route/`) its own `README.md`, plus
  the two `klt place-and-route` validation corpora
  (`place_and_route_tt_validation/`, `sky130_modexp_canary/`, each with its
  own `README.md`) — see
  [`native/README.md`](../native/README.md) for which crate each one backs.

## Shards

CI splits a Python version over several runners by test file:
`KLT_TEST_SHARD=2/4 pytest` runs the second of four shards, and unset runs
everything. [`_sharding.py`](_sharding.py) decides which shard a file is in,
from its path and `shard-weights.txt` alone, so a new test file needs no
registration. The weights only balance the shards: when one is clearly slower
than the others, paste the `shard-weights` lines from every shard of a
merge-group run's Python 3.12 jobs over the old list. Which shards run on which
event is the `test` matrix in `ci.yml`.

## Conventions

- **Golden-fixture regression** (`test_corpus.py`, `test_render_corpus.py`,
  `test_golden_deck.py`, …) compares a verb's full JSON/GDS output
  byte-for-byte against a checked-in fixture — the right bar for output that
  must not drift at all. Regenerate the fixture only when the change is a
  deliberate, understood behavior change (each of `corpus/`, `golden_deck/`,
  `golden_metrics/` documents its own regeneration command).
- **Scalar-metric regression** (`helpers/metrics_regression.py`) is the
  narrower, tolerance-based alternative for a single numeric metric (device
  count, cell count, violation count) where the interesting regression is
  "did this number move outside an acceptable band", not "is the entire
  response identical" — see `golden_metrics/README.md`.
- Everything else is an ordinary `pytest` unit/integration test against its
  matching `src/klayout_tools/` module, using the shared `helpers/` doubles
  where a real subprocess/simulator/AWS call would otherwise be needed.

## Where to look next

- [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) and
  [`docs/json-contract.md`](../docs/json-contract.md) — what a `klt` verb's
  JSON contract must satisfy; most tests assert against this shape.
- [`src/README.md`](../src/README.md) — the package under test.

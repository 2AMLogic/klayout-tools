# Test coverage (report-only)

CI measures Python line + branch coverage of `klayout_tools` on **one** version
of the test matrix (Python 3.12, to respect the
[wall-clock budget](ci-wall-clock-budget.md)), and only on merge-queue, daily
and uncovered `main`-push runs -- **not** on PR pushes (issue #8489: `--cov`
made the 3.12 leg the slowest of every PR run, and the floor ratchet matters at
the point a change lands). Each 3.12 shard uploads its own data, and the
`Tests (coverage)` job combines them
(`scripts/ci_combine_coverage.py`, issue #11405). A shard that failed or never
ran fails that job: its absence is never reported as lower coverage. It is **report-only**: there is no `fail-under` threshold. The
point is to make skip-masked gaps visible -- code that is only exercised by
Docker/oracle-gated tests that skip on most hosts -- and to give refactor and
Contracts-phase prioritisation some data.

## Where to read it

On the `Tests (coverage)` job of a merge-queue, daily or uncovered `main` run
whose 3.12 shards all passed:

- The job summary carries a per-module table (lowest
  line coverage first), rendered by `scripts/coverage_summary.py`.
- The raw `coverage.json` is uploaded as the `coverage-report` artifact
  (30-day retention).

A PR run collects no coverage: its 3.12 legs run pytest without `--cov`, so
there is no summary table or artifact, and the coverage job is skipped, not
failed. A floor breach therefore surfaces in the **merge queue**
-- the group's `Tests (coverage)` job fails on `Coverage floor (ratchet)`
and the PR is ejected from the queue -- rather than on the PR. To see where a
change stands before queuing it, run the
[scoped check](#pre-queue-scoped-check) on a module-scoped subset locally.

## Running it locally

Per the host rules, run it on a module-scoped subset, not the whole suite:

```bash
uv run --extra dev pytest tests/test_coverage_summary.py \
  --cov --cov-report=term --cov-report=json:coverage.json
python scripts/coverage_summary.py coverage.json
```

Configuration lives in `pyproject.toml` (`[tool.coverage.run]` /
`[tool.coverage.report]`): `source = ["klayout_tools"]`, `branch = true`,
and `_vendor/` omitted. A subset run reports low numbers for everything it did
not touch; that is expected. To hold only the modules a subset *did* touch to
their floors, use the [scoped check](#pre-queue-scoped-check).

## The floor (ratchet)

`coverage-baseline.json` records a line and a branch floor per `src/` module
(plus a total), in the style of `type-baseline.json`. The `Coverage floor
(ratchet)` step runs `scripts/check_coverage_baseline.py coverage.json` on the
combined report and fails when:

- a baselined module drops more than `tolerance_pct` (1.0) below its floor,
  line or branch, or the total does; or
- a module not in the baseline lands below `new_module_floor_pct` (80) line
  coverage.

Improvements and deleted modules never fail. Floors are the **minimum** over
several completed `main` runs, rounded down, because skip-gated tests make
coverage vary slightly run to run. To raise or re-seed them, download the
`coverage-report` artifacts of a few completed `main` runs (CI cancels many
runs, so pick successful ones) and run:

```bash
python3 scripts/check_coverage_baseline.py --update-baseline run1/coverage.json run2/coverage.json
```

Lowering a floor needs reviewer sign-off, as with the type baseline. The
initial seed used five completed `main` runs from 2026-11-10.

Wall-clock: the check reads an existing JSON file and takes well under a
second; it adds no test time (coverage collection itself was measured in
#3223, and is the part #8489 took off PR runs).

## Pre-queue scoped check

Because PR CI collects no coverage, a breach is otherwise first seen when the
merge queue ejects the PR, and costs a Doctor pass, a Judge pass and a second
queue attempt (issue #10132). Before requesting review of a PR that adds or
modifies `src/klayout_tools/*.py`, run the floor check yourself: on only the
changed modules, from only the tests that exercise them.

`scripts/check_coverage_baseline.py --module <path>` (repeatable) compares
just the named modules of a subset report against the same per-module floors,
`tolerance_pct` and `new_module_floor_pct` the queue uses, and never the
total. A subset can only *lower* a module's coverage, so the exit status
means:

- **0** -- every selected module is at or above its floor, so it will be in
  the queue's full run too (within the limits below).
- **1** -- the report is usable and a selected module is below its floor:
  the test selection missed a line the full suite exercises, or the change
  added one no test reaches. A prompt to check, not proof of a breach.
- **2** -- the result is not usable: a `--module` is not a measured, existing
  `src/klayout_tools/*.py` path; a selected module is absent from the report;
  a selected module has a branch floor but branch coverage was not measured;
  or `--module` was combined with `--update-baseline`.

### Recipe (Python 3.12, no native extras)

The queue measures on Python 3.12 with the `dev` and `functional-verification`
extras and no native extras. `--extra dev` matches it for everything outside
the cocotb tests. A bare `uv run --python 3.12` would replace the checkout's
`.venv`, so keep the environment outside the tree. Create a fresh temporary
directory for each collection and run the checker only if pytest succeeds.

1. From the repository root, list the covered modules this PR adds or changes.
   Run both blocks in the same Bash session. The second block uses the list
   saved by the first. If Git reports a missing merge base, fetch more history
   (for example, `git fetch --unshallow origin` in a shallow clone) and rerun
   this step.

   ```bash
   KLT_COV_RUN="$(mktemp -d "${TMPDIR:-/tmp}/klt-cov312.XXXXXX")" &&
   git fetch origin main &&
   git diff --name-only -z --diff-filter=ACMRT FETCH_HEAD...HEAD -- \
     ':(glob)src/klayout_tools/**/*.py' ':(glob,exclude)src/klayout_tools/**/_vendor/**' \
     > "$KLT_COV_RUN/modules.tmp" &&
   mv "$KLT_COV_RUN/modules.tmp" "$KLT_COV_RUN/modules" &&
   while IFS= read -r -d '' module; do
     printf '%q\n' "$module"
   done < "$KLT_COV_RUN/modules"
   ```

2. Replace the example test files with the ones that exercise those modules.
   By convention, `src/klayout_tools/foo.py` is tested by `tests/test_foo.py`.
   Include other test files that exercise the changed code. This block
   collects a fresh report and passes each path from step 1 directly to the
   checker. A successful diff with an empty list skips collection and the
   check.

   ```bash
   (
     if [[ -z "${KLT_COV_RUN:-}" || ! -f "$KLT_COV_RUN/modules" ]]; then
       printf '%s\n' 'Module discovery did not complete. Rerun step 1.' >&2
       exit 2
     fi
     if [[ ! -s "$KLT_COV_RUN/modules" ]]; then
       printf '%s\n' 'No changed covered Python modules.'
       exit 0
     fi

     module_args=()
     while IFS= read -r -d '' module; do
       module_args+=(--module "$module")
     done < "$KLT_COV_RUN/modules" || exit

     report_dir="$(mktemp -d "$KLT_COV_RUN/report.XXXXXX")" || exit
     UV_PROJECT_ENVIRONMENT="$KLT_COV_RUN/venv" uv run --frozen --python 3.12 --extra dev \
       pytest tests/test_foo.py tests/test_bar.py --cov --cov-branch --cov-report="json:$report_dir/coverage.json" &&
     python3 scripts/check_coverage_baseline.py "$report_dir/coverage.json" "${module_args[@]}"
   )
   ```

### Reading the result

A module that meets its floor is reported as such, with what was measured
(`branch` follows `line` when the module contains measured branches). A module
that does not is reported exactly as the queue reports it. Both captures below
come from `tests/test_gen_spiral_inductor_mom.py` alone, the PR #10089 case:
the first from both parameters of
`test_describe_failure_preserves_existing_output`, the second from only its
`ZeroDivisionError` one, which misses the `except GenError: raise` line.

```console
OK: src/klayout_tools/gen_spec.py: line 100.0% (floor 100.0%)
OK: scoped coverage at or above the floors in coverage-baseline.json (1 selected module(s)); the TOTAL is not checked by a scoped run.
```

```console
::error::1 coverage regression(s), 0 under-covered new module(s):
1 coverage regression(s), 0 under-covered new module(s):
  src/klayout_tools/gen_spec.py: line 95.2% < floor 100.0% (tolerance 1.0)

The test subset did not exercise every line the merge queue's full run does. Widen it and re-run (docs/guides/test-coverage.md#pre-queue-scoped-check); never re-seed the baseline from a subset report.
```

To close a gap, add `--cov-report=term-missing` to step 2 to get the missing
line numbers, then widen the test selection: the tests of the module's
neighbours, the modules it imports, and anything that names the functions the
PR touched.

```bash
grep -lE "\bfoo\b" tests/*.py   # every test file that names the module
```

Rerun step 2 until each selected module passes. A line the PR added that no
test reaches is a real gap: add the test, because the queue rejects the PR
until one covers it.

### What a pass does not establish

- Only the selected modules, for the code and configuration measured. The
  total is never checked: that stays with the queue's full run.
- Only the tests that ran. Docker-, oracle- and native-gated tests skip on
  hosts without those tools, which is why floors are a minimum across runs.
  A module that depends on them can read below its floor locally and still
  pass the queue; widen the selection first, and if the gap is only
  skip-gated tests, record that in the PR instead.
- Nothing about modules the PR changed but did not select: step 1's list is
  the selection.

Never re-seed `coverage-baseline.json` from a subset report: `--module`
refuses `--update-baseline`, and floors come from completed full `main` runs.

Record the result -- selected modules, test command, scoped outcome -- in the
PR test plan or review evidence, or why it could not be run.

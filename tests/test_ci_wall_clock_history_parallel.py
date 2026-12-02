"""#8490: the fetcher's per-run `/jobs` reads go out concurrently.

The `CI wall-clock budget` job spent 34 s per run (audit-measured) on
`Fetch the rolling comparison window`, nearly all of it the `/jobs` read per
selected run, issued one after another. Those reads are independent, so
`ci_wall_clock_gh.get_many` now sends them four at a time -- and the
fetcher's contract must not move: the payload is identical to a serial
fetch's (same runs, same order), one unreadable run still costs only that
run, and the shared `--max-api-calls` budget still stops further calls.
All against a fake `gh` executable -- never a live Actions API.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pytest

REPO_ROOT = Path(__file__).parent.parent
FETCH_SCRIPT = REPO_ROOT / "scripts" / "fetch_ci_wall_clock_history.py"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import fetch_ci_wall_clock_history as fetcher  # noqa: E402
from ci_wall_clock_gh import (  # noqa: E402
    FetchError,
    GhClient,
    TransientError,
    get_many,
)

REPO = "owner/name"
# The current run's `updated_at`, frozen as "now" so a still-running peer's
# elapsed-so-far seconds (and `generated_at`) are the same in every collect.
NOW = datetime(2026, 9, 29, 20, 0, 4, tzinfo=timezone.utc)
SLOW_SECONDS = 0.5
OPTS = {**fetcher.DEFAULTS, "workflow": "ci.yml"}


def _jobs_path(run_id: int) -> str:
    return f"repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100"


def _listing_paths() -> list[str]:
    """The fetcher's four run-list paths for the default 14-day cutoff."""
    created = "&created=" + quote(">=2026-09-15T19:39:56Z")
    base = f"repos/{REPO}/actions/workflows/ci.yml/runs"
    return [
        f"{base}?event=merge_group&status=completed&per_page=20{created}",
        f"{base}?per_page=40{created}",
        f"{base}?event=merge_group&status=failure&per_page=20{created}",
        f"{base}?event=merge_group&status=success&per_page=20{created}",
    ]


def _wf_run(
    run_id: int,
    sha: str,
    branch: str,
    start: str,
    end: str | None = None,
    *,
    status: str = "completed",
) -> dict:
    run = {
        "id": run_id,
        "head_sha": sha,
        "head_branch": branch,
        "status": status,
        "conclusion": "success" if status == "completed" else None,
        "created_at": start,
        "run_started_at": start,
    }
    if end is not None:
        run["updated_at"] = end
    return run


def _jobs_api(started: str, completed: str | None) -> dict:
    return {
        "jobs": [
            {
                "name": "Tests",
                "started_at": started,
                "completed_at": completed,
                "conclusion": "success" if completed else None,
            }
        ]
    }


def _fake_gh(
    tmp_path: Path,
    table: dict[str, object],
    *,
    slow: list[str],
    fail: list[str],
    fail_once: list[str],
) -> tuple[Path, Path, Path]:
    """A fake `gh` answering `gh api <path>` from `table`, except that a
    path in `slow` sleeps first, in `fail` always 404s, and in `fail_once`
    502s on its first call only. Returns the executable, the fail-once
    counter, and the log, which gets one `start <path>` / `end <path>`
    line per call."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    log, state, conf = (
        tmp_path / "calls.log",
        tmp_path / "fail-once",
        tmp_path / "conf.json",
    )
    log.write_text("")
    state.write_text("1")
    conf.write_text(
        json.dumps(
            {
                "table": table,
                "log": str(log),
                "state": str(state),
                "slow": slow,
                "fail": fail,
                "fail_once": fail_once,
            }
        )
    )
    gh = tmp_path / "fake-gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys, time\n"
        f"conf = json.loads(open({str(conf)!r}).read())\n"
        "path = sys.argv[-1]\n"
        "def log(line):\n"
        "    open(conf['log'], 'a').write(line + '\\n')\n"
        "log('start ' + path)\n"
        "if path in conf['slow']:\n"
        f"    time.sleep({SLOW_SECONDS})\n"
        "log('end ' + path)\n"
        "if path in conf['fail']:\n"
        "    sys.stderr.write('gh: Not Found (HTTP 404)')\n"
        "    sys.exit(1)\n"
        "if path in conf['fail_once'] and int(open(conf['state']).read()) > 0:\n"
        "    open(conf['state'], 'w').write('0')\n"
        "    sys.stderr.write('gh: Server Error (HTTP 502)')\n"
        "    sys.exit(1)\n"
        "print(json.dumps(conf['table'][path]))\n"
    )
    gh.chmod(0o755)
    return gh, state, log


def _scenario(tmp_path: Path, **behaviour: set[int]) -> tuple[Path, Path, Path]:
    """Run 900's history: two baselines (800, 801), a same-tree run (500)
    and three peers (700, 701, and 699 still in flight), listed so `collect`
    selects them in that order. Each keyword names a per-run `/jobs`
    behaviour by run id: `slow`, `fail_once`, `fail`, or `empty` (a run
    that lists no jobs)."""
    current = _wf_run(
        900, "current", "feature/x", "2026-09-29T19:39:56Z", "2026-09-29T20:00:04Z"
    )
    baselines = [
        _wf_run(800, "older", "main", "2026-09-29T14:00:00Z", "2026-09-29T14:10:00Z"),
        _wf_run(801, "older2", "main", "2026-09-29T13:00:00Z", "2026-09-29T13:10:00Z"),
        _wf_run(
            500, "current", "feature/x", "2026-09-29T18:00:00Z", "2026-09-29T18:10:00Z"
        ),
    ]
    for run in baselines:
        run["event"] = "merge_group"
        run["head_branch"] = f"gh-readonly-queue/main/pr-{run['id']}"
    peers = [
        _wf_run(
            700, "other", "feature/y", "2026-09-29T19:42:06Z", "2026-09-29T20:03:22Z"
        ),
        _wf_run(
            701, "other2", "feature/y", "2026-09-29T19:50:00Z", "2026-09-29T20:05:00Z"
        ),
        _wf_run(
            699, "other3", "feature/w", "2026-09-29T19:55:00Z", status="in_progress"
        ),
    ]
    baseline, peer, failure, success = _listing_paths()
    table: dict[str, object] = {
        f"repos/{REPO}/actions/runs/900": current,
        baseline: {"workflow_runs": baselines},
        peer: {"workflow_runs": [*peers, baselines[2]]},
        failure: {"workflow_runs": []},
        success: {"workflow_runs": []},
    }
    jobs = {
        run["id"]: _jobs_api("2026-09-29T19:40:00Z", "2026-09-29T19:45:00Z")
        for run in [*baselines, *peers]
    }
    jobs[699] = _jobs_api("2026-09-29T19:50:00Z", None)
    for run_id in behaviour.get("empty", ()):
        jobs[run_id] = {"jobs": []}
    table.update({_jobs_path(run_id): payload for run_id, payload in jobs.items()})
    paths = {key: [_jobs_path(r) for r in ids] for key, ids in behaviour.items()}
    return _fake_gh(
        tmp_path,
        table,
        slow=paths.get("slow", []),
        fail=paths.get("fail", []),
        fail_once=paths.get("fail_once", []),
    )


def _freeze_now(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: timezone | None = None) -> datetime:
            return NOW

    monkeypatch.setattr(fetcher, "datetime", _FrozenDatetime)


def _serial_get_many(client: GhClient, paths: list[str]) -> list[object | FetchError]:
    """The pre-#8490 loop, verbatim: one read at a time, a `FetchError`
    costing only its own run."""
    results: list[object | FetchError] = []
    for path in paths:
        try:
            results.append(client.get(path))
        except FetchError as exc:
            results.append(exc)
    return results


def _runs_of(payload: dict) -> list[tuple[int, tuple[str, ...]]]:
    return [(entry["run_id"], tuple(entry["roles"])) for entry in payload["runs"]]


def _in_flight_together(log: Path, run_ids: set[int]) -> None:
    """Every `/jobs` read for `run_ids` started before any of them ended:
    the proof they were issued concurrently, not one after another."""
    lines = log.read_text().splitlines()
    events = [
        (line.split()[0], any(f"/runs/{r}/jobs" in line for r in run_ids))
        for line in lines
    ]
    starts = [i for i, (kind, mine) in enumerate(events) if mine and kind == "start"]
    ends = [i for i, (kind, mine) in enumerate(events) if mine and kind == "end"]
    assert len(starts) == len(ends) == len(run_ids)
    assert max(starts) < min(ends)


def test_get_many_keeps_path_order_whatever_order_the_calls_complete(
    tmp_path: Path,
) -> None:
    """Four slow reads go out together and four fast ones follow; the
    results still come back in request order, with the one unreadable
    path's `FetchError` in its own slot rather than failing the batch."""
    slow = [_jobs_path(i) for i in range(4)]
    fast = [_jobs_path(i) for i in range(4, 8)]
    gh, _, log = _fake_gh(
        tmp_path,
        {path: {"path": path} for path in [*slow, *fast]},
        slow=slow,
        fail=[fast[0]],
        fail_once=[],
    )
    results = get_many(GhClient(str(gh), 30, 40, retry_sleep=0), [*slow, *fast])
    assert [r for r in results if not isinstance(r, FetchError)] == [
        {"path": path} for path in [*slow, *fast[1:]]
    ]
    assert isinstance(results[4], FetchError)
    assert "HTTP 404" in str(results[4])
    lines = log.read_text().splitlines()
    assert [line.split()[0] for line in lines[:4]] == ["start"] * 4
    assert [line.split()[0] for line in lines[4:8]] == ["end"] * 4


def test_collect_output_is_identical_to_a_serial_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrency changes only how long the fetch takes: against the same
    inputs `collect` produces exactly the payload the one-at-a-time loop
    did -- same runs, same order, same roles, same call count -- with an
    unreadable run (700), a run listing no jobs (500) and a 502 that clears
    on retry (701) handled as before, and the other runs still gathered."""
    slow = {800, 801, 500, 700}
    gh, _, log = _scenario(
        tmp_path / "parallel", slow=slow, fail={700}, fail_once={701}, empty={500}
    )
    reference, _, _ = _scenario(
        tmp_path / "serial", fail={700}, fail_once={701}, empty={500}
    )
    _freeze_now(monkeypatch)

    client = GhClient(str(gh), 30, 40, retry_sleep=0)
    parallel = fetcher.collect(client, REPO, "900", OPTS)
    _in_flight_together(log, slow)

    monkeypatch.setattr(fetcher, "get_many", _serial_get_many)
    serial_client = GhClient(str(reference), 30, 40, retry_sleep=0)
    serial = fetcher.collect(serial_client, REPO, "900", OPTS)

    assert parallel == serial
    assert parallel["schema_version"] == 1
    assert parallel["error"] is None
    assert _runs_of(parallel) == [
        (800, ("baseline",)),
        (801, ("baseline",)),
        (701, ("peer",)),
        (699, ("peer",)),
    ]
    assert parallel["runs"][3]["jobs"] == {"Tests": 604}
    assert parallel["runs"][3]["partial_jobs"] == ["Tests"]
    assert client.calls == serial_client.calls == 12


def test_tight_budget_retains_the_runs_a_serial_fetch_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#8499 review: when the budget cannot cover every read's retries, a
    later read must not take the slot an earlier one's retry needs. Five
    reads precede the `/jobs` loop, so a budget of 9 leaves four calls. A
    502 on baseline 800 that clears on retry is slow, so it lands after the
    other reads' first attempts: serially 500, 800 (two calls) and 801 spend
    the four and peer 700 is refused; with every read issued at once 700's
    first attempt took the slot 800's retry needed, and 800 was lost. The
    run ids and roles kept -- not just their count -- must be the serial
    fetch's, at the same call count."""
    gh, _, _ = _scenario(tmp_path / "parallel", slow={800}, fail_once={800})
    reference, _, _ = _scenario(tmp_path / "serial", fail_once={800})
    _freeze_now(monkeypatch)

    client = GhClient(str(gh), 30, 9, retry_sleep=0)
    parallel = fetcher.collect(client, REPO, "900", OPTS)

    monkeypatch.setattr(fetcher, "get_many", _serial_get_many)
    serial_client = GhClient(str(reference), 30, 9, retry_sleep=0)
    serial = fetcher.collect(serial_client, REPO, "900", OPTS)

    assert _runs_of(serial) == [
        (500, ("same-tree",)),
        (800, ("baseline",)),
        (801, ("baseline",)),
    ]
    assert _runs_of(parallel) == _runs_of(serial)
    assert parallel == serial
    assert client.calls == serial_client.calls == 9


class _ScriptedGh(GhClient):
    """The real retry and budget logic over scripted answers: each call to
    a path pops that path's next outcome (`ok`, a transient `502`, a
    permanent `404`; `ok` once the script runs out). Later paths answer
    sooner, so reads finish in the reverse of the order they started and a
    scheduler that favours whoever is ready first would show it. Records
    how many calls were ever in flight at once."""

    def __init__(self, script: dict[int, list[str]], max_calls: int) -> None:
        super().__init__("gh", 30, max_calls, retry_sleep=0)
        self.script = {n: list(outcomes) for n, outcomes in script.items()}
        self.in_flight = self.peak = 0
        self._tally = threading.Lock()

    def _attempt(self, path: str) -> object:
        index = int(path)
        with self._tally:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        try:
            time.sleep(0.001 * (8 - index))
            pending = self.script.get(index, [])
            outcome = pending.pop(0) if pending else "ok"
        finally:
            with self._tally:
                self.in_flight -= 1
        if outcome == "502":
            raise TransientError(f"{path}: HTTP 502")
        if outcome == "404":
            raise FetchError(f"{path}: HTTP 404")
        return {"path": path}


def _outcomes(results: list[object | FetchError]) -> list[tuple[str, object]]:
    return [
        (type(r).__name__, str(r)) if isinstance(r, FetchError) else ("ok", r)
        for r in results
    ]


@pytest.mark.parametrize("budget", range(0, 19))
def test_get_many_matches_the_serial_loop_at_every_budget(budget: int) -> None:
    """The invariant behind the tight-budget regression, swept over every
    budget from nothing to enough for all sixteen attempts the script
    needs: payloads, errors (including which reads the budget refused) and
    the call count are the serial loop's, whatever the retries do to the
    order reads finish in."""
    script = {
        0: ["502", "ok"],
        2: ["502", "502", "502"],
        3: ["404"],
        4: ["502", "502", "ok"],
        6: ["502"],
        7: ["502", "502", "502"],
    }
    paths = [str(n) for n in range(8)]
    serial_client = _ScriptedGh(script, budget)
    serial = _serial_get_many(serial_client, paths)
    client = _ScriptedGh(script, budget)
    assert _outcomes(get_many(client, paths)) == _outcomes(serial)
    assert client.calls == serial_client.calls == min(budget, 16)


def test_get_many_keeps_the_window_full_when_the_budget_has_room() -> None:
    """Parity is not bought by going serial: with a budget that covers every
    read's worst case four reads are in flight at once."""
    client = _ScriptedGh({0: ["502", "ok"]}, 40)
    get_many(client, [str(n) for n in range(8)])
    assert client.peak == 4


def test_budget_exhausted_mid_parallel_stops_further_calls(tmp_path: Path) -> None:
    """Five reads come before the `/jobs` loop (the current run and four
    listings), so a budget of 7 lets exactly two of the six `/jobs` reads
    through; the other four are refused without a call. The fetch is still
    a valid, partial history with exit 0, exactly as when the budget ran
    out mid-loop serially."""
    gh, _, log = _scenario(tmp_path)
    budget = tmp_path / "budget.json"
    budget.write_text(json.dumps({"rolling_window": {"history_not_before": ""}}))
    out = tmp_path / "history.json"
    result = subprocess.run(
        [
            "python3",
            str(FETCH_SCRIPT),
            "--repo",
            REPO,
            "--run-id",
            "900",
            "--out",
            str(out),
            "--budget",
            str(budget),
            "--gh",
            str(gh),
            "--baseline-runs",
            "15",
            "--retry-sleep",
            "0",
            "--max-api-calls",
            "7",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(out.read_text())
    assert payload["error"] is None
    assert len(payload["runs"]) == 2
    starts = [
        line for line in log.read_text().splitlines() if line.startswith("start ")
    ]
    assert len(starts) == 7
    assert "history: 2 run(s) in 7 API call(s)" in result.stdout

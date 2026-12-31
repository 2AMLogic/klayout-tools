"""``batch_jobs`` on a ``klt signoff --attest`` command check (issue #11686):
the fleet jobs the command's child ``klt`` processes published, read back
from the launch's batch job ledger (``test_sim_batch_ledger`` is the writer)
and attached to the live ``--format json`` result only.

A declared command stands in for a wrapper whose last step is ``klt sim
--backend batch`` and which deletes its scratch directory before it exits.
Nothing reaches ``aws`` or S3: the one test that runs a real ``klt sim`` in
the child installs the fake batch transport there first.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

from klayout_tools import _provenance
from klayout_tools.cli import main
from klayout_tools.signoff_attest_env import (
    BatchJobLedger,
    batch_job_ledger,
    command_env,
)
from klayout_tools.sim_batch_ledger import LEDGER_ENV, LEDGER_FILENAME
from test_signoff_attest_ledger import _commands, _record_run, _repo
from test_signoff_attest_ledger import _inv as _ledger_inv
from test_signoff_attest_local_only_carry import _repo as _carry_repo
from test_signoff_attest_local_only_carry import _seed

_TESTS = Path(__file__).resolve().parent

#: Two fleet jobs and what their collections observed, as a wrapper's
#: ``klt sim`` children would publish them.
_TWO_JOBS = (
    "ledger.published('klt-sim-000000000001', 4)\n"
    "ledger.collected('klt-sim-000000000001', '/outputs/1')\n"
    "ledger.observed('/outputs/1', {'runner_klt_version': '0.10.0',"
    " 'runner_compatibility': 'match', 'client_klt_version': '0.10.0'})\n"
    "ledger.published('klt-sim-000000000002', 1)\n"
)
_ONE_JOB = (
    "ledger.published('klt-sim-000000000001', 4)\n"
    "ledger.collected('klt-sim-000000000001', '/outputs/1')\n"
    "ledger.observed('/outputs/1', {'runner_klt_version': '0.10.0',"
    " 'runner_compatibility': 'match', 'client_klt_version': '0.10.0'})\n"
)
_TWO_ENTRIES = [
    {
        "job_id": "klt-sim-000000000001",
        "unit_count": 4,
        "runner_klt_version": "0.10.0",
        "runner_compatibility": "match",
        "client_klt_version": "0.10.0",
    },
    {
        "job_id": "klt-sim-000000000002",
        "unit_count": 1,
        "runner_klt_version": None,
        "runner_compatibility": None,
        "client_klt_version": None,
    },
]


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """Neither ledger leaks in from the host, and no batch job memory does
    from another test in this process."""
    monkeypatch.delenv(LEDGER_ENV, raising=False)
    monkeypatch.delenv("KLT_SIGNOFF_ATTEST_LEDGER", raising=False)


def _klt(body: str, *args: str, exit_code: int = 0) -> list[str]:
    """A declared command that imports the ledger module as a child ``klt``
    would, runs ``body``, then exits with ``exit_code``."""
    source = textwrap.dedent(body) + f"\nsys.exit({exit_code})\n"
    return [sys.executable, "-c", "import os, sys\n" + source, *args]


def _wrapper(body: str, exit_code: int = 0) -> list[str]:
    """A wrapper: a scratch directory holding its receipts, the ``klt sim``
    publishes, the scratch removed -- the case the issue describes."""
    return _klt(
        "import json, shutil, tempfile\n"
        "from klayout_tools import sim_batch_ledger as ledger\n"
        "scratch = tempfile.mkdtemp(prefix='wrapper-scratch-')\n"
        "with open(os.path.join(scratch, 'batch-receipt.json'), 'w') as handle:\n"
        "    json.dump({'job_id': 'klt-sim-000000000001'}, handle)\n"
        f"{body}"
        "shutil.rmtree(scratch)\n"
        "assert not os.path.exists(scratch)\n",
        exit_code=exit_code,
    )


def _attest(inventory: str, *extra) -> int:
    return main(
        [
            "signoff",
            "--attest",
            "9",
            "--inventory",
            inventory,
            "--format",
            "json",
            *extra,
        ]
    )


def _by_name(result: dict) -> dict[str, dict]:
    return {check["name"]: check for check in _commands(result)}


# --------------------------------------------------------------------------- #
# The end-to-end case: a real ``klt sim`` in the child, on the fake fleet
# --------------------------------------------------------------------------- #

_REAL_SIM = textwrap.dedent(
    """
    import json, os, shutil, sys, tempfile
    from pathlib import Path
    sys.path.insert(0, __TESTS__)
    from helpers.subprocess_fakes import fake_completed
    from klayout_tools import _provenance, sim
    from klayout_tools import sim_batch as sb
    from test_sim_batch import _FakeRunner, _batch_request, _identity, _sim_report
    from test_sim_batch import _status, _write_body, _write_request

    scratch = Path(tempfile.mkdtemp(prefix='cold-start-scratch-'))
    runner = _FakeRunner()
    runner.default = fake_completed(_status('done'))
    version = _provenance.klt_version()
    runner.outputs = {
        'report.json': _sim_report(),
        'runner_identity.json': _identity(version),
    }
    sb._run_subprocess = runner
    sb.time.sleep = runner.sleep
    _write_body(scratch)
    request = _write_request(scratch, _batch_request(scratch))
    report = sim.run_sim(str(request), artifacts_dir=os.path.join(scratch, 'sim'))
    with open(os.path.join(scratch, 'sim-report.json'), 'w') as handle:
        json.dump(report, handle)
    # What the issue's wrapper leaves behind, then removes: the receipt and
    # the report, both naming the fleet job.
    assert os.path.exists(os.path.join(scratch, 'sim', 'batch-receipt.json'))
    shutil.rmtree(scratch)
    assert not os.path.exists(scratch)
    sys.exit(0 if report['corners'][0]['status'] == 'pass' else 1)
    """
).replace("__TESTS__", repr(str(_TESTS)))


def test_a_child_klt_sim_job_reaches_the_live_result_after_the_scratch_is_gone(
    tmp_path, capsys
):
    repo = _repo(tmp_path)
    argv = [sys.executable, "-c", _REAL_SIM]
    inventory = _ledger_inv(repo, [{"name": "cold_start", "argv": argv}])
    out = repo / "evidence" / "item9.json"

    assert _attest(inventory, "-o", str(out)) == 0

    result = json.loads(capsys.readouterr().out)
    [check] = _by_name(result).values()
    [job] = check["batch_jobs"]
    version = _provenance.klt_version()
    assert job["job_id"].startswith("klt-sim-")
    assert {k: v for k, v in job.items() if k != "job_id"} == {
        "unit_count": 1,
        "runner_klt_version": version,
        "runner_compatibility": "match",
        "client_klt_version": version,
    }
    assert "batch_jobs" not in out.read_text()


def test_the_written_envelope_and_the_check_diff_ignore_the_jobs(tmp_path, capsys):
    repo = _repo(tmp_path)
    argv = _wrapper(_ONE_JOB)
    inventory = _ledger_inv(
        repo,
        [
            {"name": "cold_start", "argv": argv},
            {"name": "no-fleet", "argv": [sys.executable, "-c", "pass"]},
        ],
    )
    out = repo / "evidence" / "item9.json"

    assert _attest(inventory, "-o", str(out)) == 0

    live = json.loads(capsys.readouterr().out)
    by_name = _by_name(live)
    assert by_name["cold_start"]["batch_jobs"] == [_TWO_ENTRIES[0]]
    assert "batch_jobs" not in by_name["no-fleet"]
    assert "batch_jobs" not in out.read_text()

    assert _attest(inventory, "--check", str(out)) == 0

    checked = json.loads(capsys.readouterr().out)
    assert checked["status"] == "match"
    assert _by_name(checked["fresh"])["cold_start"]["batch_jobs"] == [_TWO_ENTRIES[0]]
    assert checked["drift"] == []  # a new job id is not drift


def test_every_job_a_command_published_is_listed_once_in_order(tmp_path, capsys):
    repo = _repo(tmp_path)
    inventory = _ledger_inv(repo, [{"name": "cold_start", "argv": _wrapper(_TWO_JOBS)}])

    assert _attest(inventory) == 0

    [check] = _by_name(json.loads(capsys.readouterr().out)).values()
    assert check["batch_jobs"] == _TWO_ENTRIES


def test_a_job_submitted_before_the_command_timed_out_is_still_named(tmp_path, capsys):
    repo = _repo(tmp_path)
    argv = _klt(
        "import time\n"
        "from klayout_tools import sim_batch_ledger as ledger\n"
        + _ONE_JOB
        + "time.sleep(60)\n"
    )
    inventory = _ledger_inv(
        repo, [{"name": "cold_start", "argv": argv, "timeout_s": 2}]
    )

    assert _attest(inventory) == 3

    [check] = _by_name(json.loads(capsys.readouterr().out)).values()
    assert (check["error"], check["passed"]) == ("timeout", False)
    assert check["batch_jobs"] == [_TWO_ENTRIES[0]]


def test_a_job_a_failing_command_published_is_still_named(tmp_path, capsys):
    repo = _repo(tmp_path)
    inventory = _ledger_inv(
        repo, [{"name": "cold_start", "argv": _wrapper(_ONE_JOB, exit_code=7)}]
    )

    assert _attest(inventory) == 3

    [check] = _by_name(json.loads(capsys.readouterr().out)).values()
    assert (check["exit_status"], check["passed"]) == (7, False)
    assert check["batch_jobs"] == [_TWO_ENTRIES[0]]


# --------------------------------------------------------------------------- #
# Attribution: only the launch that published the jobs carries them
# --------------------------------------------------------------------------- #


def test_only_the_command_that_published_the_jobs_carries_them(tmp_path, capsys):
    repo = _repo(tmp_path)
    plain = [sys.executable, "-c", "import sys; sys.exit(0)"]
    inventory = _ledger_inv(
        repo,
        [
            {"name": "plain", "argv": plain},
            {"name": "cold_start", "argv": _wrapper(_TWO_JOBS)},
            {"name": "plain-again", "argv": plain},
        ],
    )

    assert _attest(inventory) == 0

    by_name = _by_name(json.loads(capsys.readouterr().out))
    assert "batch_jobs" not in by_name["plain"]
    assert by_name["cold_start"]["batch_jobs"] == _TWO_ENTRIES
    assert "batch_jobs" not in by_name["plain-again"]


def test_a_ledger_served_check_never_presents_an_earlier_runs_jobs(
    tmp_path, capsys, monkeypatch
):
    """The reuse ledger replays the outcome of the launch that recorded it;
    that launch's jobs are history, not something this run published."""
    repo = _repo(tmp_path)
    argv = _wrapper(_ONE_JOB)
    inventory = _ledger_inv(repo, [{"name": "cold_start", "argv": argv}])
    monkeypatch.setenv("KLT_SIGNOFF_ATTEST_LEDGER", str(tmp_path / "ledger"))

    assert _record_run(repo, argv) == 0
    recorded = json.loads(capsys.readouterr().out)
    assert recorded["recorded"] is True
    assert "batch_jobs" not in recorded

    assert _attest(inventory) == 0

    [check] = _by_name(json.loads(capsys.readouterr().out)).values()
    assert check["ledger_sourced"] is True
    assert check["reused"]["entry"] == recorded["ledger_entry"]["entry"]
    assert "batch_jobs" not in check


def test_a_carried_local_only_check_carries_no_jobs(tmp_path, capsys):
    repo = _carry_repo(tmp_path)
    argv = _wrapper(_TWO_JOBS)
    inventory, out = _seed(repo, argv)

    assert _attest(inventory, "-o", str(out), "--skip-local-only") == 0

    result = json.loads(capsys.readouterr().out)

    # The check was carried, not run: nothing of this run's launches is on it.
    assert [check["role"] for check in result["skipped_checks"]] == ["cold_start"]
    assert "batch_jobs" not in json.dumps(result)


def test_a_launch_that_published_nothing_has_no_field_even_after_one_that_did(
    tmp_path, capsys
):
    """Each launch's ledger is its own: a later command in the same build
    never reads the previous one's jobs."""
    repo = _repo(tmp_path)
    inventory = _ledger_inv(
        repo,
        [
            {"name": "cold_start", "argv": _wrapper(_ONE_JOB)},
            {"name": "audit", "argv": [sys.executable, "-c", "pass"]},
        ],
    )

    assert _attest(inventory) == 0

    by_name = _by_name(json.loads(capsys.readouterr().out))
    assert by_name["cold_start"]["batch_jobs"] == [_TWO_ENTRIES[0]]
    assert "batch_jobs" not in by_name["audit"]


# --------------------------------------------------------------------------- #
# Robustness: garbage, missing support, an unreadable ledger
# --------------------------------------------------------------------------- #


def test_garbage_in_the_ledger_warns_nothing_and_decides_nothing(tmp_path, capsys):
    repo = _repo(tmp_path)
    argv = _klt(
        "import os\n"
        "from klayout_tools import sim_batch_ledger as ledger\n"
        "path = os.path.join(os.environ['KLT_BATCH_JOB_LEDGER'],"
        f" {LEDGER_FILENAME!r})\n"
        "with open(path, 'a') as handle:\n"
        '    handle.write(\'not json\\n{"job_id": "../etc/passwd"}\\n\')\n'
        '    handle.write(\'{"job_id": "klt-sim-000000000009",'
        ' "unit_count": 2, "bucket": "acct-123-bucket"}\\n\')\n'
        '    handle.write(\'{"job_id": "klt-sim-000000000009",'
        ' "drop": true}\\n\')\n'
    )
    inventory = _ledger_inv(repo, [{"name": "cold_start", "argv": argv}])

    assert _attest(inventory) == 0

    [check] = _by_name(json.loads(capsys.readouterr().out)).values()
    assert check["batch_jobs"] == [
        {
            "job_id": "klt-sim-000000000009",
            "unit_count": 2,
            "runner_klt_version": None,
            "runner_compatibility": None,
            "client_klt_version": None,
        }
    ]
    assert "acct-123-bucket" not in json.dumps(check["batch_jobs"])


def test_a_child_klt_without_the_support_records_nothing(tmp_path, capsys):
    repo = _repo(tmp_path)
    argv = _klt(
        "import os\n"
        "assert 'KLT_BATCH_JOB_LEDGER' in os.environ\n"
        "print('ran a klt that knows nothing of the ledger')\n"
    )
    inventory = _ledger_inv(repo, [{"name": "cold_start", "argv": argv}])

    assert _attest(inventory) == 0

    [check] = _by_name(json.loads(capsys.readouterr().out)).values()
    assert check["passed"] is True
    assert "batch_jobs" not in check


def test_an_unreadable_ledger_warns_and_reads_as_no_job(tmp_path, capsys):
    (tmp_path / LEDGER_FILENAME).mkdir()  # where the file should be: a directory
    ledger = BatchJobLedger(str(tmp_path))

    assert ledger.collect() == ()
    assert "could not read the batch job ledger" in capsys.readouterr().err
    assert ledger.collect() == ()  # read once, warned of once
    assert capsys.readouterr().err == ""


def test_a_ledger_that_cannot_be_made_warns_and_hands_the_command_nothing(
    monkeypatch, capsys
):
    def _refused(*args, **kwargs):
        raise PermissionError("mkdtemp refused")

    monkeypatch.setattr(tempfile, "mkdtemp", _refused)

    with batch_job_ledger() as ledger:
        assert ledger.path is None
        assert ledger.collect() == ()
        assert LEDGER_ENV not in command_env(ledger=ledger)
    assert "could not create the batch job ledger" in capsys.readouterr().err


def test_the_ledger_directory_is_removed_after_the_launch(tmp_path, capsys):
    argv = _klt(
        "import os\n"
        "path = os.environ['KLT_BATCH_JOB_LEDGER']\n"
        f"with open({str(tmp_path / 'seen')!r}, 'a') as handle:\n"
        "    handle.write(path + '\\n')\n"
    )
    repo = _repo(tmp_path)
    inventory = _ledger_inv(repo, [{"name": "cold_start", "argv": argv}])

    assert _attest(inventory) == 0
    [handed] = (tmp_path / "seen").read_text().splitlines()

    assert os.path.isabs(handed) and not os.path.exists(handed)


# --------------------------------------------------------------------------- #
# The environment a launch hands its command
# --------------------------------------------------------------------------- #


def test_command_env_names_this_launchs_ledger_and_drops_an_inherited_one(
    monkeypatch,
):
    """A nested attest's declared commands must never append to the outer
    attest's ledger, so the variable is this launch's directory or absent."""
    monkeypatch.setenv(LEDGER_ENV, "/inherited/by/a/nested/attest")

    assert LEDGER_ENV not in command_env()
    assert LEDGER_ENV not in command_env(ledger=BatchJobLedger(None))
    assert command_env(ledger=BatchJobLedger("/this/launch"))[LEDGER_ENV] == (
        "/this/launch"
    )

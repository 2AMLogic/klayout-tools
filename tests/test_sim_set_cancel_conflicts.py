"""``klt sim --cancel <dir>/set-manifest.json`` against a set that is still
running and against members on different job stores (issue #12616). Each case
is refused before any cancel is sent or the manifest is changed.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from helpers.cancel_map_fakes import install
from helpers.cancel_set_fakes import cancel, receipt, records, write_request, write_set
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set
from klayout_tools.cli import main
from klayout_tools.output_lock import hold_output_dir
from klayout_tools.sim_batch_observer import current_job_observer
from klayout_tools.sim_decks_jobs import EARLIER_JOBS_FILENAME, JobReceipt
from klayout_tools.sim_set_cancel import SET_DESTINATION_CODE
from klayout_tools.sim_set_runtime import _Manifest, _record_job
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _config,
    _provision_script,
    _write_body,
)
from test_sim_batch_async import _stderr_json

HERE = "us-east-1"


@pytest.fixture
def runner(tmp_path, monkeypatch):
    return install(tmp_path, monkeypatch)


def _refused(runner, capsys, path, code, *args):
    """The message of a refusal that sent nothing and changed nothing."""
    before = path.read_bytes()
    assert main(["sim", *args, "--cancel", str(path), "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == code
    assert runner.cancelled == []
    assert path.read_bytes() == before
    return error["message"]


@contextmanager
def _in_thread(work, started):
    """``work(release)`` on another thread, from ``started`` to its end."""
    release = threading.Event()
    thread = threading.Thread(target=work, args=(release,))
    thread.start()
    try:
        assert started.wait(30)
        yield
    finally:
        release.set()
        thread.join(30)
    assert not thread.is_alive()


@pytest.mark.parametrize(
    "named_by",
    ["bucket", "provision script", "environment", "inherited script", "unavailable"],
)
def test_interrupted_corner_jobs_in_different_stores_are_refused(
    tmp_path, runner, monkeypatch, capsys, named_by
):
    """The real set uploads two jobs to different buckets. Both receipts
    confirm the same region, but neither names a bucket."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(sb.BUCKET_ENV)
    _write_body(tmp_path)
    (tmp_path / "other").mkdir()
    env = "BATCH_JOB_BUCKET=other-store\nBATCH_JOBS_PREFIX=jobs\n"
    script = _provision_script(tmp_path / "other", fleet_env=env)
    first, second = _batch_request(tmp_path), _batch_request(tmp_path)
    second["batch"].update(bucket="other-store", provision_script_path=str(script))
    if named_by in ("provision script", "environment", "inherited script"):
        del second["batch"]["bucket"]
    if named_by == "environment":
        monkeypatch.setenv(sb.BUCKET_ENV, "other-store")
    if named_by in ("environment", "inherited script"):
        monkeypatch.setenv(
            sb.PROVISION_SCRIPT_ENV, second["batch"].pop("provision_script_path")
        )
    for name, request in (("a", first), ("b", second)):
        (tmp_path / f"{name}.json").write_text(json.dumps(request))

    def interrupted(argv, timeout_s):
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            raise KeyboardInterrupt
        return runner(argv, timeout_s)

    with monkeypatch.context() as patch:
        patch.setattr(sb, "_run_subprocess", interrupted)
        sim_set.run_sim_set(
            ["a.json", "b.json"], outdir=str(tmp_path / "out"), max_in_flight=1
        )
    path = tmp_path / "out" / sim_set.MANIFEST_FILENAME
    members = json.loads(path.read_text())["requests"]
    for member, bucket in zip(members, (FAKE_BUCKET, "other-store"), strict=True):
        kept = json.loads(Path(member["dir"], sb.BATCH_RECEIPT_FILENAME).read_text())
        assert [kept["job_id"]] == member["job_ids"]
        assert kept["region"] == HERE
        assert "bucket_sha256" not in kept
        assert runner.argvs_matching(
            "cp", f"s3://{bucket}/jobs/{kept['job_id']}/job.json"
        )
    capsys.readouterr()
    runner.calls.clear()
    if named_by == "unavailable":
        # Both relative request paths are now unavailable. B exists only in
        # the other store, so a read of its job.json here returns 404.
        monkeypatch.chdir(path.parent)
        path = Path(path.name)
        runner.queue(
            f"/{members[1]['job_id']}/job.json",
            fake_completed("", returncode=254, stderr="Not Found"),
        )

    message = _refused(
        runner, capsys, path, SET_DESTINATION_CODE, str(tmp_path / "a.json")
    )

    if named_by == "unavailable":
        assert members[1]["job_id"] in message
        assert len(runner.argvs_matching("head-object")) == 2
    else:
        assert "for member 1, its request b.json selects" in message
        assert "different batch bucket_sha256 " in message
        assert runner.calls == []


def test_a_member_inheriting_a_different_prefix_is_refused(
    tmp_path, runner, monkeypatch, capsys
):
    path = write_set(tmp_path, [["A"], ["B"]], receipts=False)
    first = tmp_path / "req0.request.json"
    write_request(
        first, region=HERE, provision_script_path=str(_provision_script(tmp_path))
    )
    write_request(tmp_path / "req1.request.json", region=HERE)
    other = tmp_path / "other"
    other.mkdir()
    env = f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=elsewhere\n"
    monkeypatch.setenv(
        sb.PROVISION_SCRIPT_ENV, str(_provision_script(other, fleet_env=env))
    )

    message = _refused(runner, capsys, path, SET_DESTINATION_CODE, str(first))

    assert "different batch jobs_prefix" in message
    assert runner.calls == []


@pytest.mark.parametrize("source", ["environment", "fleet"])
@pytest.mark.parametrize("inherited", ["primary", "second"])
def test_capacity_refused_members_keep_their_launch_profiles(
    tmp_path, runner, monkeypatch, capsys, source, inherited
):
    """A pins the cancel profile. B inherits its own even without a receipt."""
    monkeypatch.chdir(tmp_path)
    _write_body(tmp_path)
    first = _batch_request(tmp_path)
    first["batch"]["profile"] = "primary"
    Path("a.json").write_text(json.dumps(first))
    Path("b.json").write_text(json.dumps(_batch_request(tmp_path)))
    if source == "environment":
        monkeypatch.setenv(sb.PROFILE_ENV, inherited)
    with Path("batch-fleet.env").open("a") as fleet:
        profile = "overridden" if source == "environment" else inherited
        fleet.write(f"BATCH_SUBMIT_PROFILE={profile}\n")
    for _ in "ab":
        runner.queue("launch", fake_completed("", returncode=75, stderr="fleet full"))

    sim_set.run_sim_set(["a.json", "b.json"], outdir="out", max_in_flight=1)

    launches = [argv for argv in runner.calls if argv[1] == "launch"]
    assert [argv[argv.index("--profile") + 1] for argv in launches] == [
        "primary",
        inherited,
    ]
    assert not list(Path("out").rglob(sb.BATCH_RECEIPT_FILENAME))
    path = Path("out") / sim_set.MANIFEST_FILENAME
    capsys.readouterr()
    runner.calls.clear()
    if inherited != "primary":
        message = _refused(runner, capsys, path, SET_DESTINATION_CODE, "a.json")
        assert "different batch profile" in message
        assert runner.calls == []
    else:
        assert cancel(path, capsys, request="a.json")[0] == 0
        assert runner.cancelled == [argv[3] for argv in launches]


def test_a_bad_request_setting_cannot_hide_a_conflicting_bucket(
    tmp_path, runner, capsys
):
    path = write_set(tmp_path, [["A"], ["B"]])
    write_request(tmp_path / "req1.request.json", bucket="other-store", profile=1)

    _refused(runner, capsys, path, SET_DESTINATION_CODE)
    assert runner.calls == []


@pytest.mark.parametrize("stderr", ["Not Found", "AccessDenied"])
def test_every_job_with_an_unproven_store_is_checked_before_cancellation(
    tmp_path, runner, capsys, stderr
):
    """A corner receipt names only the last job. An older attempt of the
    second member must also be found, even with matching current settings."""
    path = write_set(tmp_path, [["A"], ["old", "new"]])
    runner.queue("jobs/old/job.json", fake_completed("", returncode=254, stderr=stderr))

    message = _refused(runner, capsys, path, SET_DESTINATION_CODE)

    assert "old" in message
    assert [argv[-1] for argv in runner.calls] == [
        "jobs/A/job.json",
        "jobs/old/job.json",
    ]


def test_only_a_job_with_an_incomplete_local_store_needs_a_probe(
    tmp_path, runner, capsys
):
    path = write_set(tmp_path, [["explicit"], ["old", "new"]], receipts=False)
    write_request(
        tmp_path / "req0.request.json",
        region=HERE,
        bucket=FAKE_BUCKET,
        jobs_prefix="jobs",
    )
    JobReceipt(
        str(path.parent / "req1"), _config(tmp_path), "new", {}, {"deck": "0" * 64}
    ).mark("launching")

    assert cancel(path, capsys)[0] == 0

    assert [argv[-1] for argv in runner.argvs_matching("head-object")] == [
        "jobs/old/job.json"
    ]
    assert runner.cancelled == ["explicit", "old", "new"]


def test_the_location_a_deck_receipt_records_is_compared(tmp_path, runner, capsys):
    path = write_set(tmp_path, [["A"], ["B"]], receipts=False)
    for index, (job, store) in enumerate([("A", FAKE_BUCKET), ("B", "other-store")]):
        config = _config(tmp_path, bucket=store)
        directory = str(path.parent / f"req{index}")
        JobReceipt(directory, config, job, {}, {"deck": "0" * 64}).mark("launching")

    message = _refused(runner, capsys, path, SET_DESTINATION_CODE)

    assert "for member 1, " in message
    assert "records a different batch bucket_sha256 " in message


@pytest.mark.parametrize("region", [HERE, "eu-west-1"])
def test_archived_locations_are_checked_only_for_the_sets_jobs(
    tmp_path, runner, capsys, region
):
    """Each new deck submission archives the previous receipt. Reusing the
    directory leaves only the archive to place B, in the same store as A."""
    path = write_set(tmp_path, [["A"], ["B"]], receipts=False)
    write_request(tmp_path / "req0.request.json", region=HERE)
    write_request(tmp_path / "req1.request.json", region=HERE)
    directory = path.parent / "req1"
    for job, where in [("unrelated", "other"), ("B", region), ("latest", HERE)]:
        config = _config(tmp_path, region=where)
        JobReceipt(str(directory), config, job, {}, {"deck": "0" * 64}).mark(
            "launching"
        )

    if region != HERE:
        message = _refused(runner, capsys, path, SET_DESTINATION_CODE)
        assert EARLIER_JOBS_FILENAME in message
        assert "different batch region" in message
        assert runner.calls == []
    else:
        assert cancel(path, capsys)[0] == 0
        assert runner.cancelled == ["A", "B"]
        assert [argv[-1] for argv in runner.argvs_matching("head-object")] == [
            "jobs/A/job.json"
        ]


@pytest.mark.parametrize(
    "archive",
    [
        "{",
        '{"jobs": {}}',
        '{"jobs": [{}]}',
        '{"jobs": [{"entry": {"job_id": "B", "job_id": "other"}}]}',
    ],
)
def test_an_unreadable_deck_archive_blocks_cancellation(
    tmp_path, runner, capsys, archive
):
    path = write_set(tmp_path, [["A"], ["B"]])
    (path.parent / "req1" / EARLIER_JOBS_FILENAME).write_text(archive)

    message = _refused(runner, capsys, path, SET_DESTINATION_CODE)

    assert EARLIER_JOBS_FILENAME in message
    assert runner.calls == []


def test_every_state_the_set_flushes_is_cancelled_from_its_list(
    tmp_path, runner, monkeypatch, capsys
):
    """The set writes ``job_ids``, then ``job_id``, so the second can lag."""
    path = write_set(tmp_path, [["A"]])
    write_request(tmp_path / "req0.request.json", region=HERE)
    (member,) = json.loads(path.read_text())["requests"]
    manifest = _Manifest(str(path), [member["request"]], [member["dir"]])
    states = []
    flush = manifest._flush
    monkeypatch.setattr(
        manifest, "_flush", lambda: (flush(), states.append(path.read_text()))
    )
    for job in "AB":
        _record_job(manifest, 0)(job)

    seen = []
    for state in states:
        path.write_text(state)
        runner.cancelled.clear()
        assert cancel(path, capsys)[0] == 0
        (member,) = json.loads(state)["requests"]
        assert runner.cancelled == member["job_ids"]
        seen.append((member["job_ids"], member["job_id"]))
    assert seen == [
        (["A"], None),
        (["A"], "A"),
        (["A", "B"], "A"),
        (["A", "B"], None),
    ]


@pytest.mark.parametrize("symlink", [False, True])
def test_a_running_set_with_members_elsewhere_is_refused(
    tmp_path, runner, monkeypatch, capsys, symlink
):
    """Without ``-o`` the second member's directory is not below the manifest's,
    and once the first has ended nothing else shows that the set still runs."""
    monkeypatch.chdir(tmp_path)
    requests = ["one/a.request.json", "two/b.request.json"]
    for request in requests:
        Path(request).parent.mkdir()
        write_request(Path(request))
    second = threading.Event()

    def run_set(release):
        def run(path, *, artifacts_dir, **kwargs):
            job = "A" if path == requests[0] else "B"
            current_job_observer().on_job(job)
            os.makedirs(artifacts_dir, exist_ok=True)
            Path(artifacts_dir, sb.BATCH_RECEIPT_FILENAME).write_text(
                json.dumps(receipt(job))
            )
            if job == "B":
                second.set()
                release.wait(30)
            return {"status": "pass", "environment": {"remote": {"job_id": job}}}

        sim_set.run_sim_set(requests, run=run, max_in_flight=1)

    path = tmp_path / "one" / ".klt" / "sim" / sim_set.MANIFEST_FILENAME
    if symlink:
        archived = tmp_path / "archive.json"
        archived.write_text("preserve this archive")
        path.parent.mkdir(parents=True)
        path.symlink_to(archived)
        # The first flush would replace the link and leave the lock on the
        # archive. Refuse this layout before either member can start.
        release = threading.Event()
        release.set()
        with pytest.raises(sim_set.SimError, match="symbolic link"):
            run_set(release)
        assert not second.is_set()
        assert path.is_symlink()
        assert archived.read_text() == "preserve this archive"
        return
    with _in_thread(run_set, second):
        _refused(runner, capsys, path, "outdir_locked")

    assert cancel(path, capsys)[0] == 0
    assert runner.cancelled == ["A", "B"]
    assert records(path) == {"A": "cancelled", "B": "cancelled"}


@pytest.mark.parametrize("failure", ["interrupt", "report"])
def test_an_abandoned_worker_cannot_overwrite_a_completed_cancel(
    tmp_path, runner, monkeypatch, capsys, failure
):
    """B can still be blocked outside the manifest directory when the set ends."""
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    paths = [tmp_path / name / "request.json" for name in "AB"]
    for path in paths:
        path.parent.mkdir()
        write_request(path, region=HERE)
    release = threading.Event()
    workers = []

    def run(path, *, artifacts_dir, **kwargs):
        job = Path(path).parent.name
        observer = current_job_observer()
        observer.on_job(job)
        if job == "B":
            workers.append(threading.current_thread())
            observer.on_state(job, "pending")
            release.wait(30)
            if failure == "interrupt":
                raise KeyboardInterrupt
            # A file at the report directory causes write_member_report to fail.
            Path(artifacts_dir).parent.mkdir(parents=True, exist_ok=True)
            Path(artifacts_dir).touch()
        return {"status": "pass", "environment": {"remote": {"job_id": job}}}

    manifest = paths[0].parent / ".klt" / "sim" / sim_set.MANIFEST_FILENAME
    try:
        result = sim_set.run_sim_set(
            list(map(str, paths)), run=run, max_in_flight=1, capacity_wait_s=0.05
        )
        assert result["requests"][1]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
        capsys.readouterr()
        assert cancel(manifest, capsys)[0] == 0
        assert runner.cancelled == ["A", "B"]
        assert records(manifest) == {"A": "cancelled", "B": "cancelled"}
        saved = manifest.read_bytes()
    finally:
        release.set()
        for worker in workers:
            worker.join(30)
    (worker,) = workers
    assert not worker.is_alive()
    assert manifest.read_bytes() == saved
    runner.cancelled.clear()
    assert cancel(manifest, capsys)[0] == 0
    assert runner.cancelled == []


@pytest.mark.parametrize("owned", ["manifest", "directory"])
def test_a_set_does_not_start_over_an_owned_manifest(
    tmp_path, runner, monkeypatch, capsys, owned
):
    """Another set writes it, or ``--cancel`` owns its directory."""
    monkeypatch.chdir(tmp_path)
    _write_body(tmp_path)
    (tmp_path / "a.json").write_text(json.dumps(_batch_request(tmp_path)))
    path = tmp_path / "out" / sim_set.MANIFEST_FILENAME
    # Ends a set that does start, so that it fails here instead of polling.
    full = fake_completed("", returncode=75, stderr="error: fleet is full")
    runner.queue("launch", full)
    held = threading.Event()

    def hold(release):
        with hold_output_dir(path if owned == "manifest" else path.parent):
            held.set()
            release.wait(30)

    with _in_thread(hold, held):
        argv = ["sim", "--batch-set", "a.json", "-o", "out", "--format", "json"]
        assert main(argv) == 1

    error = _stderr_json(capsys)["error"]
    assert error["code"] == "outdir_locked"
    assert ("pass a distinct -o" in error["message"]) == (owned == "manifest")
    assert not path.exists()
    assert runner.argvs_matching("launch") == []


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_the_manifest_keeps_its_permissions(tmp_path, runner, capsys, mode):
    path = write_set(tmp_path, [["A"]])
    path.chmod(mode)
    other = tmp_path / "other.json"
    other.write_text("kept")
    # A file already at a name that can be predicted is not written through.
    Path(f"{path}.tmp.{os.getpid()}").symlink_to(other)

    assert cancel(path, capsys)[0] == 0

    assert records(path) == {"A": "cancelled"}
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert other.read_text() == "kept"

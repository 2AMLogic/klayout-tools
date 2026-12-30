"""Issue #11882: an ``--attach`` without the submit's ``--timeout-s`` names the
flag and the value, for one job and for a shard map.

Drives the CLI, the real receipt / shard-map writers and readers over the fake
Batch transport.
"""

import json

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    fake_completed,
)

_TEMPERATURES = [0, 1, 2, 3]

#: ``(sharded, submit_only)``; a blocking submit is stopped by its poll timeout.
SUBMITS = [
    pytest.param(False, False, id="job-blocking"),
    pytest.param(False, True, id="job-submit-only"),
    pytest.param(True, False, id="map-blocking"),
    pytest.param(True, True, id="map-submit-only"),
]


def _request(tmp_path, *, sharded=False, **overrides):
    if sharded:
        overrides["corners"] = {"temperature_c": _TEMPERATURES}
    request = _batch_request(tmp_path, **overrides)
    request["batch"]["poll_timeout_s"] = 0.0
    return request


def _cli(capsys, *argv):
    code = main(["sim", *map(str, argv), "--format", "json"])
    captured = capsys.readouterr()
    if captured.out:
        return code, json.loads(captured.out)
    # The error envelope is the last thing written to stderr.
    return code, json.loads(captured.err[captured.err.index("{\n") :])


class _Submitted:
    """A job (or two shard jobs) submitted and not yet collected."""

    def __init__(
        self,
        tmp_path,
        monkeypatch,
        capsys,
        sharded,
        submit_only,
        *,
        timeout_s="600",
        interrupt=False,
        **request,
    ):
        if sharded:
            monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
            self.runner, _ = _split_runner(monkeypatch)
        else:
            self.runner = _FakeRunner()
            self.runner.outputs = {"report.json": _sim_report()}
            _install_fake_batch_transport(monkeypatch, runner=self.runner)
        self.runner.default = fake_completed(_status("running"))
        self.tmp_path, self.capsys, self.sharded = tmp_path, capsys, sharded
        _write_body(tmp_path)
        self.path = tmp_path / "request.json"
        self.write(**request)
        self.out = tmp_path / "out"

        flags = [] if timeout_s is None else ["--timeout-s", timeout_s]
        flags += ["--hosts", "2"] if sharded else []
        flags += ["--submit-only"] if submit_only else []
        argv = [self.path, *flags, "-o", self.out]
        if interrupt:
            restore = _interrupt_before_second_launch(monkeypatch)
            with pytest.raises(KeyboardInterrupt):
                _cli(capsys, *argv)
            restore()
            capsys.readouterr()
        else:
            _cli(capsys, *argv)

        if sharded:
            self.record = self.out / sb.BATCH_SHARDS_FILENAME
            self.target = str(self.record)
        else:
            self.record = self.out / sb.BATCH_RECEIPT_FILENAME
            self.target = json.loads(self.record.read_text())["job_id"]
        self.runner.default = fake_completed(_status("done"))
        self.runner.calls.clear()

    def write(self, **overrides):
        request = _request(self.tmp_path, sharded=self.sharded, **overrides)
        self.path.write_text(json.dumps(request))

    def attach(self, *flags):
        argv = [self.path, "--attach", self.target, *flags, "-o", self.out]
        return _cli(self.capsys, *argv)

    def assert_nothing_launched(self):
        assert self.runner.argvs_matching("launch", "--apply") == []
        self.assert_no_job_created()

    def assert_no_job_created(self):
        # No replacement job was created: nothing uploaded a `job.json`.
        assert not [
            argv
            for argv in self.runner.calls
            if "cp" in argv and argv[argv.index("cp") + 2].endswith("/job.json")
        ]

    def assert_refused(self, code, report):
        assert code == 1, report
        assert report["error"]["code"] == "resume_fingerprint_mismatch", report
        assert self.runner.argvs_matching("status.json") == []
        assert self.runner.argvs_matching("outputs/") == []
        self.assert_nothing_launched()
        return report["error"]["message"]

    def assert_collected(self, code, report):
        # No measurements, so a collected report grades `not_checked` (exit 4).
        assert (code, report.get("status")) == (4, "not_checked"), report
        units = len(_TEMPERATURES) if self.sharded else 1
        assert [c["status"] for c in report["corners"]] == ["pass"] * units, report
        assert self.runner.argvs_matching("outputs/")
        self.assert_nothing_launched()


def _interrupt_before_second_launch(monkeypatch):
    """Stop the client between two shard launches; returns the undo."""
    launch, calls = sb.launch_job, []

    def interrupted(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return launch(*args, **kwargs)

    monkeypatch.setattr(sb, "launch_job", interrupted)
    return lambda: monkeypatch.setattr(sb, "launch_job", launch)


def _is_blocking_map(sharded, submit_only):
    """A blocking sharded run's map records no request digest to refuse with."""
    return sharded and not submit_only


@pytest.mark.parametrize("timeout_s", ["600", "600.5"])
@pytest.mark.parametrize(("sharded", "submit_only"), SUBMITS)
def test_attach_without_the_flag_collects_or_names_it(
    tmp_path, monkeypatch, capsys, sharded, submit_only, timeout_s
):
    job = _Submitted(
        tmp_path, monkeypatch, capsys, sharded, submit_only, timeout_s=timeout_s
    )

    code, report = job.attach()

    if _is_blocking_map(sharded, submit_only):
        job.assert_collected(code, report)
    else:
        message = job.assert_refused(code, report)
        assert f"pass --timeout-s {timeout_s}" in message
        # Every job was launched, so there is nothing to warn about.
        assert "--collect-partial" not in message


@pytest.mark.parametrize("legacy", [False, True], ids=["recorded", "older-record"])
@pytest.mark.parametrize(("sharded", "submit_only"), SUBMITS)
def test_attach_with_the_flag_collects(
    tmp_path, monkeypatch, capsys, sharded, submit_only, legacy
):
    job = _Submitted(tmp_path, monkeypatch, capsys, sharded, submit_only)
    if legacy:
        document = json.loads(job.record.read_text())
        document.pop("submitted_timeout_s", None)
        job.record.write_text(json.dumps(document))

    job.assert_collected(*job.attach("--timeout-s", "600"))


@pytest.mark.parametrize(("sharded", "submit_only"), SUBMITS)
def test_older_record_attached_without_the_flag_refuses_as_before(
    tmp_path, monkeypatch, capsys, sharded, submit_only
):
    job = _Submitted(tmp_path, monkeypatch, capsys, sharded, submit_only)
    document = json.loads(job.record.read_text())
    document.pop("submitted_timeout_s", None)
    job.record.write_text(json.dumps(document))

    code, report = job.attach()

    if _is_blocking_map(sharded, submit_only):
        job.assert_collected(code, report)
    else:
        assert "--timeout-s" not in job.assert_refused(code, report)


@pytest.mark.parametrize("flags", [[], ["--timeout-s", "600"]], ids=["no-flag", "flag"])
@pytest.mark.parametrize(("sharded", "submit_only"), SUBMITS)
def test_a_changed_analysis_is_still_refused(
    tmp_path, monkeypatch, capsys, sharded, submit_only, flags
):
    job = _Submitted(tmp_path, monkeypatch, capsys, sharded, submit_only)
    job.write(analysis={"kind": "tran", "args": "2n 2u"})

    message = job.assert_refused(*job.attach(*flags))

    if flags:
        assert "--timeout-s" not in message


@pytest.mark.parametrize("sharded", [False, True], ids=["job", "map"])
def test_flag_equal_to_the_request_field_is_named(
    tmp_path, monkeypatch, capsys, sharded
):
    """``--timeout-s 600`` records ``600.0``; the file's ``600`` digests apart."""
    options = {"timeout_s": 600}
    job = _Submitted(tmp_path, monkeypatch, capsys, sharded, True, options=options)

    assert "--timeout-s 600" in job.assert_refused(*job.attach())
    job.assert_collected(*job.attach("--timeout-s", "600"))


@pytest.mark.parametrize(
    ("value", "named"),
    [
        (900, "options.timeout_s 900, an integer"),
        (0.0, "options.timeout_s 0.0, a value"),
        (-2.5, "options.timeout_s -2.5, a value"),
    ],
    ids=["integer", "zero-float", "negative-float"],
)
@pytest.mark.parametrize("sharded", [False, True], ids=["job", "map"])
def test_a_value_the_flag_cannot_express_is_not_answered_with_it(
    tmp_path, monkeypatch, capsys, sharded, value, named
):
    """No flag at submit: an integer typed as ``--timeout-s`` digests as a float,
    and the flag rejects zero and below. Restoring the file collects."""
    job = _Submitted(
        tmp_path,
        monkeypatch,
        capsys,
        sharded,
        True,
        timeout_s=None,
        options={"timeout_s": value},
    )
    job.write(options={"timeout_s": 30})

    message = job.assert_refused(*job.attach())

    assert named in message
    assert "set it in the request file" in message
    assert "pass --timeout-s" not in message
    job.write(options={"timeout_s": value})
    job.assert_collected(*job.attach())


@pytest.mark.parametrize("partial", [False, True], ids=["plain", "collect-partial"])
@pytest.mark.parametrize("heartbeat", ["exited", "unreadable"])
def test_following_the_hint_after_an_interrupted_submit(
    tmp_path, monkeypatch, capsys, partial, heartbeat
):
    """A plain attach can launch the recorded job even if the heartbeat read
    fails. The refusal warns about both cases and names the collection-only flag."""
    job = _Submitted(tmp_path, monkeypatch, capsys, True, True, interrupt=True)
    document = json.loads(job.record.read_text())
    rows = document["shards"]
    assert [row["state"] for row in rows] == ["launched", "submitted"]
    job_id = rows[1]["job_id"]
    if heartbeat == "unreadable":
        # Model a still-running submitter on another host whose record is hidden.
        job.runner.heartbeats.rewrite(state="running", locks=[])
        job.runner.heartbeats.failing = {"list"}

    message = job.assert_refused(*job.attach())

    assert "pass --timeout-s 600" in message
    assert "a plain --attach or --resume can launch it" in message
    assert "even if the submitter heartbeat cannot be read" in message
    assert "Use --attach --collect-partial to collect without launching" in message

    # The unstarted job publishes no status: the probe, then the launch's check.
    for _ in range(2):
        job.runner.queue(f"{job_id}/status.json", fake_completed(returncode=1))
    flags = ["--collect-partial"] if partial else []
    code, report = job.attach("--timeout-s", "600", *flags)

    remote = report["environment"]["remote"]
    if heartbeat == "unreadable":
        assert remote["submitter"]["liveness"] == "unknown"
        assert remote["submitter"]["detail"] == "a submitter record could not be read"
    else:
        assert remote["submitter"]["liveness"] == "exited"

    if partial:
        job.assert_nothing_launched()
        unfinished = remote["unfinished_shards"]
        assert [(s["job_id"], s["state"]) for s in unfinished] == [
            (job_id, "unlaunched")
        ]
        updated = json.loads(job.record.read_text())
        assert [row["state"] for row in updated["shards"]] == ["collected", "submitted"]
        assert (
            updated["submitted_timeout_s"] == document["submitted_timeout_s"] == 600.0
        )
        assert updated["owner_record"] == document["owner_record"]
    else:
        launches = job.runner.argvs_matching("launch", "--apply")
        assert [argv[3] for argv in launches] == [job_id]
        job.assert_no_job_created()
        assert [c["status"] for c in report["corners"]] == ["pass"] * 4, report
        assert (code, report["status"]) == (4, "not_checked")

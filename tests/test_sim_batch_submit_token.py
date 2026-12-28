"""``klt sim --submit-only --submit-token``: the caller's own name for a
submission, stored with the staged job and read back by ``--job-status``
(issue #10745). The client-side record is ``test_sim_batch_submit_record.py``.

Every test uses the fake bucket; nothing here reaches ``aws`` or S3.
"""

from __future__ import annotations

import json

import pytest

from helpers.batch_submit_fakes import (
    CASES,
    ClientStopped,
    FakeBucket,
    corner_case,
    deck_case,
    fix_job_id,
    install,
    records,
    submit_prepared,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_decks, sim_decks_shard_map
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_submit_record as sbr
from klayout_tools import sim_decks_split_submit as split_submit
from klayout_tools.cli import main
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _corner_points,
    _status,
    _write_body,
)
from test_sim_decks import _publish_runner, batch_deck_request

TOKEN = "nightly-42.attempt_1"


@pytest.fixture
def bucket(monkeypatch):
    return install(monkeypatch, FakeBucket())


def _submit(path, out, **kwargs):
    return sim.run_sim(str(path), submit_only=True, artifacts_dir=str(out), **kwargs)


def _job_status(path, job_id):
    return sba.read_job_status(json.loads(path.read_text()), job_id)


# --------------------------------------------------------------------------- #
# Stored with the staged job, read back by --job-status
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("state", [None, "running", "done"])
def test_job_status_returns_the_token(tmp_path, bucket, case, state):
    path = case(tmp_path)
    job_id = _submit(path, tmp_path / "out", submit_token=TOKEN)["job_id"]
    bucket.status = None if state is None else _status(state)

    status = _job_status(path, job_id)

    assert status["state"] == (state or sba.PENDING_STATE)
    assert status["submit_token"] == TOKEN


def test_named_deck_submit_keeps_the_init_recording_warning(
    tmp_path, bucket, monkeypatch
):
    _publish_runner(monkeypatch, "0.10.5")
    path = deck_case(tmp_path, options={"ngspice_init": ["set ngbehavior=hsa"]})

    payload = _submit(path, tmp_path / "out", submit_token=TOKEN)

    assert _job_status(path, payload["job_id"])["submit_token"] == TOKEN
    assert any(
        finding["code"] == "batch_deck_ngspice_init_unrecorded"
        and finding["source"] == "manifest"
        for finding in payload["diagnostics"]
    )


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("state", [None, "running"])
def test_a_text_output_profile_does_not_lose_the_token(tmp_path, bucket, case, state):
    bucket.profile_output = "text"
    path = case(tmp_path)
    job_id = _submit(path, tmp_path / "out", submit_token=TOKEN)["job_id"]
    bucket.status = None if state is None else _status(state)

    assert _job_status(path, job_id)["submit_token"] == TOKEN


@pytest.mark.parametrize("case", CASES)
def test_a_job_staged_but_never_launched_carries_the_token(tmp_path, bucket, case):
    bucket.stop_at = "launch"
    path = case(tmp_path)

    with pytest.raises(ClientStopped):
        _submit(path, tmp_path / "out", submit_token=TOKEN)

    [staged] = bucket.jobs
    assert _job_status(path, staged)["submit_token"] == TOKEN
    [record] = records(tmp_path / "out")
    assert (record["job_id"], record["submit_token"]) == (staged, TOKEN)


@pytest.mark.parametrize("state", [None, "running"])
def test_a_job_without_a_token_reports_no_field(tmp_path, bucket, state):
    path = corner_case(tmp_path)
    job_id = _submit(path, tmp_path / "out")["job_id"]
    bucket.status = None if state is None else _status(state)

    assert "submit_token" not in _job_status(path, job_id)


@pytest.mark.parametrize(
    "answer",
    [
        fake_completed("", returncode=255, stderr=f"AccessDenied on {FAKE_BUCKET}"),
        fake_completed("", returncode=255, stderr="Unable to locate credentials"),
    ],
)
def test_a_failed_token_read_keeps_the_status_and_warns(
    tmp_path, bucket, capsys, answer
):
    path = corner_case(tmp_path)
    job_id = _submit(path, tmp_path / "out", submit_token=TOKEN)["job_id"]
    bucket.status = _status("running")
    bucket.queue("head-object", answer)
    capsys.readouterr()

    status = _job_status(path, job_id)

    assert status["state"] == "running"
    assert "submit_token" not in status
    err = capsys.readouterr().err
    assert (
        f"could not read the submit token or request identity of batch job {job_id}"
        in err
    )
    assert FAKE_BUCKET not in err


@pytest.mark.parametrize(
    "head", ["", "[]", "{}", '{"Metadata": null}', '{"Metadata": {"submit-token": 7}}']
)
def test_a_head_without_a_usable_token_reports_no_field(tmp_path, bucket, head):
    path = corner_case(tmp_path)
    job_id = _submit(path, tmp_path / "out", submit_token=TOKEN)["job_id"]
    bucket.status = _status("running")
    bucket.queue("head-object", fake_completed(head))

    assert "submit_token" not in _job_status(path, job_id)


def test_a_job_whose_spec_is_gone_still_reports_its_status(tmp_path, bucket, capsys):
    bucket.status = _status("done")

    status = _job_status(corner_case(tmp_path), "klt-sim-expired")

    assert status["state"] == "done"
    assert "submit_token" not in status
    assert "submit token" not in capsys.readouterr().err


def test_the_cli_round_trips_the_token(tmp_path, bucket, capsys):
    path = corner_case(tmp_path)
    argv = ["sim", str(path), "--submit-only", "--submit-token", TOKEN]
    assert main([*argv, "--format", "json"]) == 0
    job_id = json.loads(capsys.readouterr().out)["job_id"]

    read = ["sim", str(path), "--job-status", job_id]
    assert main([*read, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["submit_token"] == TOKEN
    assert main([*read, "--format", "text"]) == 0
    assert f"submit_token: {TOKEN}" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# What the token leaves alone
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", CASES)
def test_the_token_changes_only_the_job_json_metadata(
    tmp_path, monkeypatch, bucket, case
):
    """Same job id and clock, with and without a token: the same payload, the
    same receipt and the same ``job.json`` body."""

    class _Clock(sba.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 23, tzinfo=tz)

    monkeypatch.setattr(sba, "datetime", _Clock)
    fix_job_id(monkeypatch, "klt-sim-fixed")
    path = case(tmp_path)
    seen = []
    for token in (None, TOKEN):
        bucket.calls.clear()
        out = tmp_path / (token or "plain")
        payload = _submit(path, out, submit_token=token)
        receipt = (out / sb.BATCH_RECEIPT_FILENAME).read_text()
        body = bucket.jobs["klt-sim-fixed"]["body"]
        seen.append((payload, receipt, body))
        # The identity is always stored; the token adds its key (#11675).
        assert bool(bucket.argvs_matching("--metadata")) is True
        stored = bucket.jobs["klt-sim-fixed"]["metadata"]
        assert ("submit-token" in stored) is (token is not None)

    assert seen[0] == seen[1]
    assert TOKEN not in json.dumps(seen[1])


def test_the_token_leaves_the_digest_of_a_deck_list_without_a_batch_block(
    tmp_path, monkeypatch, bucket
):
    """A deck receipt hashes an emptied ``batch`` block differently from an
    absent one, so the token must not travel in the request."""
    path = deck_case(tmp_path)
    request = json.loads(path.read_text())
    batch = request.pop("batch")
    path.write_text(json.dumps(request))
    monkeypatch.setenv(sb.BUCKET_ENV, batch["bucket"])
    monkeypatch.setenv(sb.PROVISION_SCRIPT_ENV, batch["provision_script_path"])

    plain = _submit(path, tmp_path / "a")
    named = _submit(path, tmp_path / "b", submit_token=TOKEN)

    assert named["request_sha256"] == plain["request_sha256"]


# --------------------------------------------------------------------------- #
# Refusals: before any S3 write, by name
# --------------------------------------------------------------------------- #

_INVALID = ["", " ", "a b", "a/b", "a=b", "a,b", "tok\n", "é", "x" * 129]


@pytest.mark.parametrize("token", _INVALID)
def test_an_invalid_token_is_refused_before_any_upload(tmp_path, bucket, token):
    with pytest.raises(sim.SimError) as err:
        _submit(corner_case(tmp_path), tmp_path / "out", submit_token=token)

    assert err.value.code == sbr.SUBMIT_TOKEN_INVALID_CODE
    assert bucket.calls == []
    assert not (tmp_path / "out").exists()


def test_the_longest_token_is_accepted(tmp_path, bucket):
    result = _submit(corner_case(tmp_path), tmp_path / "out", submit_token="x" * 128)
    assert bucket.jobs[result["job_id"]]["metadata"]["submit-token"] == "x" * 128


def test_the_cli_reports_an_invalid_token_with_its_code(tmp_path, bucket, capsys):
    argv = ["sim", str(corner_case(tmp_path)), "--submit-only"]

    assert main([*argv, "--submit-token", "a b", "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == sbr.SUBMIT_TOKEN_INVALID_CODE
    assert bucket.calls == []


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(
    "mode",
    [
        {},
        {"dry_run": True},
        {"dry_run": True, "submit_only": True},
        {"attach_job_id": "klt-sim-deadbeef"},
        {"resume": True},
    ],
)
def test_a_run_that_is_not_a_submit_refuses_the_token(tmp_path, bucket, case, mode):
    with pytest.raises(sim.SimError) as err:
        sim.run_sim(
            str(case(tmp_path)),
            artifacts_dir=str(tmp_path / "out"),
            submit_token=TOKEN,
            **mode,
        )

    assert err.value.code == sbr.SUBMIT_TOKEN_UNSUPPORTED_CODE
    assert "--submit-token" in str(err.value)
    assert bucket.calls == []


def test_a_sharded_corner_submit_refuses_the_token(tmp_path, bucket):
    corners = {"temperature_c": [-40, 125]}

    with pytest.raises(sim.SimError) as err:
        _submit(
            corner_case(tmp_path, corners=corners),
            tmp_path / "out",
            hosts=2,
            submit_token=TOKEN,
        )

    assert err.value.code == sbr.SUBMIT_TOKEN_UNSUPPORTED_CODE
    assert "2 jobs" in str(err.value)
    assert bucket.calls == []
    assert not (tmp_path / "out" / sb.BATCH_SHARDS_FILENAME).exists()


def test_a_split_deck_submit_refuses_the_token(tmp_path, bucket):
    with pytest.raises(sim.SimError) as err:
        _submit(
            deck_case(tmp_path),
            tmp_path / "out",
            max_units_per_job=1,
            submit_token=TOKEN,
        )

    assert err.value.code == sbr.SUBMIT_TOKEN_UNSUPPORTED_CODE
    assert "2 jobs" in str(err.value)
    assert bucket.calls == []
    assert not (tmp_path / "out" / sb.BATCH_SHARDS_FILENAME).exists()


def _save_one_job_deck_map(path, out):
    """A pending shard map holding the whole deck list as its only job."""
    request = sim.load_request(str(path))
    prepared = split_submit._prepare(
        request,
        [[deck["id"] for deck in request["decks"]]],
        request_dir=str(path.parent),
    )
    out.mkdir()
    split_submit._new_plan(
        request,
        prepared,
        str(out / sb.BATCH_SHARDS_FILENAME),
        sim_decks_shard_map.job_location(prepared[0].config),
        str(out.parent / "staging"),
    )


@pytest.mark.parametrize("launched", [False, True], ids=["pending", "launched"])
def test_a_saved_one_job_deck_map_refuses_the_token(tmp_path, bucket, launched):
    path, out = deck_case(tmp_path), tmp_path / "out"
    _save_one_job_deck_map(path, out)
    if launched:  # the control: without a token the saved map does submit
        assert len(_submit(path, out)["shards"]) == 1
        assert len(bucket.jobs) == 1
    saved = (out / sb.BATCH_SHARDS_FILENAME).read_bytes()
    bucket.calls.clear()

    with pytest.raises(sim.SimError) as err:
        _submit(path, out, submit_token=TOKEN)

    assert err.value.code == sbr.SUBMIT_TOKEN_UNSUPPORTED_CODE
    assert "--submit-token" in str(err.value)
    assert bucket.calls == []  # no upload, no launch
    assert (out / sb.BATCH_SHARDS_FILENAME).read_bytes() == saved


@pytest.mark.parametrize("case", CASES)
def test_the_cli_names_the_backend_first_for_a_token_off_batch(
    tmp_path, bucket, capsys, case
):
    argv = ["sim", str(case(tmp_path)), "--backend", "local", "--submit-only"]

    code = main([*argv, "--submit-token", TOKEN, "--format", "json"])

    assert code == 1
    captured = capsys.readouterr()
    error = json.loads(captured.out or captured.err)["error"]
    assert error["code"] == "submit_only_unsupported"
    assert bucket.calls == []


@pytest.mark.parametrize(
    ("mode", "named"),
    [
        ([], "--submit-only"),
        (["--batch-set", "REQUEST"], "--batch-set"),
        (["--submit-only", "--op-lint"], "--op-lint"),
        (["--submit-only", "--dry-run"], "--dry-run"),
        (["--submit-only", "--attach", "klt-sim-a"], "--attach"),
        (["--job-status", "klt-sim-a"], "--job-status"),
        (["--job-status", ""], "--job-status"),
        (["--cancel", "klt-sim-a"], "--cancel"),
        (["--list-jobs"], "--list-jobs"),
        (["--check", "REQUEST"], "--check"),
        (["--regrade", "REQUEST"], "--regrade"),
    ],
)
def test_cli_modes_that_submit_nothing_refuse_the_token_by_name(
    tmp_path, bucket, capsys, mode, named
):
    path = str(corner_case(tmp_path))
    argv = [path if arg == "REQUEST" else arg for arg in mode]
    if "REQUEST" not in mode:
        argv = [path, *argv]

    code = main(["sim", *argv, "--submit-token", TOKEN, "--format", "json"])

    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "--submit-token" in message
    assert named in message
    assert bucket.calls == []


# --------------------------------------------------------------------------- #
# The Python entry points below `run_sim` hold the same rule
# --------------------------------------------------------------------------- #


def _submit_corners_directly(tmp_path, token):
    return sba.submit_only(
        request=_batch_request(tmp_path),
        corner_points=_corner_points(1),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=120.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "out"),
        submit_token=token,
    )


def _run_decks_directly(tmp_path, token, *, backend="batch", **mode):
    return sim_decks.run_deck_request(
        batch_deck_request(tmp_path),
        request_dir=str(tmp_path),
        backend=backend,
        artifacts_dir=str(tmp_path / "out"),
        submit_token=token,
        **mode,
    )


_DIRECT = [
    _submit_corners_directly,
    lambda tmp_path, token: _run_decks_directly(tmp_path, token, submit_only=True),
    submit_prepared,
]
_DIRECT_IDS = ["corners", "decks", "prepared"]


@pytest.mark.parametrize("entry", _DIRECT, ids=_DIRECT_IDS)
def test_a_direct_submit_stores_a_valid_token(tmp_path, bucket, entry):
    result = entry(tmp_path, TOKEN)

    stored = bucket.jobs[result["job_id"]]["metadata"]
    assert stored["submit-token"] == TOKEN
    assert set(stored) == {
        "submit-token",
        "request-sha256",
        "unit-count",
        "shard-index",
        "shard-count",
    }


@pytest.mark.parametrize("entry", _DIRECT, ids=_DIRECT_IDS)
@pytest.mark.parametrize("token", ["two words", "", "x" * 129])
def test_a_direct_submit_refuses_an_invalid_token(tmp_path, bucket, entry, token):
    with pytest.raises(sim.SimError) as err:
        entry(tmp_path, token)

    assert err.value.code == sbr.SUBMIT_TOKEN_INVALID_CODE
    assert bucket.calls == []
    assert records(tmp_path / "out") == []


@pytest.mark.parametrize(
    "mode",
    [
        {},
        {"dry_run": True},
        {"dry_run": True, "submit_only": True},
        {"attach_job_id": "klt-sim-deadbeef"},
        {"resume": True},
        {"backend": "local", "submit_only": True},
        {"backend": "remote", "submit_only": True},
    ],
)
def test_deck_dispatch_refuses_a_token_it_cannot_store(
    tmp_path, monkeypatch, bucket, mode
):
    def dispatched(*args, **kwargs):
        raise AssertionError("the deck list was dispatched")

    # A missing refusal must fail here, not poll a fake fleet or reach a real host.
    monkeypatch.setattr(sim_decks, "_run_decks_offhost", dispatched)
    monkeypatch.setattr(sim_decks, "_run_decks_local", dispatched)

    with pytest.raises(sim.SimError) as err:
        _run_decks_directly(tmp_path, TOKEN, **mode)

    assert err.value.code == sbr.SUBMIT_TOKEN_UNSUPPORTED_CODE
    assert bucket.calls == []
    assert not (tmp_path / "out").exists()

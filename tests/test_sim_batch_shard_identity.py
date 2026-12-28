"""A collected shard map keeps the request identity a later ``--attach``
checks (issue #9983). ``--attach`` rewrites ``batch-shards.json`` as it
collects; that rewrite used to drop ``request_sha256`` / ``request_sections``,
after which ``shard_map_mismatch`` had nothing to compare and a re-attach of
a differing request was accepted. Split from test_sim_batch_shard_attach.py
to keep both under the per-file size limit."""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_shards as sbs
from klayout_tools.cli import main
from test_sim_batch import (
    _SET_MEASUREMENT,
    _batch_request,
    _corner_points,
    _grade_shard_reports,
    _split_runner,
    _write_body,
)
from test_sim_batch_async import _attach_shards, _submit_shards
from test_sim_batch_shard_attach import _identity
from test_sim_batch_submit_preserves_state import _serve_uploaded_contracts

_UNIT_IDS = [f"tt_1.800_{i}" for i in range(10)]


def test_collected_shard_map_keeps_the_identity_a_reattach_is_checked_against(
    tmp_path, monkeypatch
):
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path, cap=2)
    path = payload["manifest_path"]
    identity = _identity(path)

    corners, _, _ = _attach_shards(tmp_path, request, path)

    assert [c["corner_id"] for c in corners] == _UNIT_IDS
    assert _identity(path) == identity

    # The original request still attaches, collecting every unit in order.
    corners, _, _ = _attach_shards(tmp_path, request, path)
    assert [c["corner_id"] for c in corners] == _UNIT_IDS
    assert _identity(path) == identity

    # Another cap is refused by field, before any fleet call, and leaves the
    # map as the collect wrote it.
    other = {**request, "batch": {**request["batch"], "max_units_per_job": 4}}
    before = open(path, "rb").read()
    calls = len(runner.calls)
    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, other, path)

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "differing request field(s): batch.max_units_per_job" in str(err.value)
    assert open(path, "rb").read() == before
    assert len(runner.calls) == calls


def test_attach_carries_a_legacy_digest_forward_verbatim(tmp_path, monkeypatch):
    """A map recording the pre-#4878 whole-request digest and no section
    digests is rewritten with exactly that, and still refuses another
    request."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    path = payload["manifest_path"]
    legacy = {"request_sha256": sbs.legacy_request_sha256(request)}
    document = json.loads(open(path).read())
    document["request_sha256"] = legacy["request_sha256"]
    del document["request_sections"]
    open(path, "w").write(json.dumps(document))

    corners, _, _ = _attach_shards(tmp_path, request, path)

    assert len(corners) == 10
    assert _identity(path) == legacy
    other = {**request, "batch": {**request["batch"], "max_units_per_job": 2}}
    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, other, path)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "request_sha256: map" in str(err.value)


def test_attach_leaves_a_map_that_records_no_identity_without_one(
    tmp_path, monkeypatch
):
    """A blocking run's map records no digest: its rewrite invents none from
    the attaching request, so any request still attaches, as before."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    path = payload["manifest_path"]
    document = json.loads(open(path).read())
    del document["request_sha256"], document["request_sections"]
    open(path, "w").write(json.dumps(document))

    corners, _, _ = _attach_shards(tmp_path, request, path)

    assert len(corners) == 10
    assert _identity(path) == {}
    other = {**request, "batch": {**request["batch"], "max_units_per_job": 2}}
    corners, _, _ = _attach_shards(tmp_path, other, path)
    assert len(corners) == 10
    assert _identity(path) == {}


def test_a_resubmit_still_records_the_request_it_submitted(tmp_path, monkeypatch):
    """Retention is for attaches and resumes: a ``--submit-only`` re-run keeps
    recording its own request, the one its caller attaches with next."""
    _split_runner(monkeypatch)
    # The changed request is admitted only against the uploaded contracts.
    _serve_uploaded_contracts(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, first = _submit_shards(tmp_path)
    other = {**request, "batch": {**request["batch"], "poll_timeout_s": 12345}}

    second = sba.submit_only(
        request=other,
        corner_points=_corner_points(10),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=120.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        shard_fingerprint="fp-async",
    )

    path = first["manifest_path"]
    assert second["manifest_path"] == path
    assert _identity(path)["request_sha256"] == second["request_sha256"]
    corners, _, _ = _attach_shards(tmp_path, other, path)
    assert len(corners) == 10
    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, request, path)
    assert "differing request field(s): batch.poll_timeout_s" in str(err.value)


def _four_unit_request(tmp_path) -> str:
    """A 4-unit corner request file; `_grade_shard_reports` makes each shard
    job answer with the request's own corner ids."""
    path = tmp_path / "corners.json"
    path.write_text(
        json.dumps(
            _batch_request(
                tmp_path,
                corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1, 2, 3]},
                measurements=[_SET_MEASUREMENT],
            )
        )
    )
    return str(path)


def test_cli_reattach_of_a_collected_shard_map_keeps_the_request_guard(
    tmp_path, monkeypatch, capsys
):
    """The issue's CLI reproduction: submit, attach, then attach again under
    another `--max-units-per-job`."""
    runner, _ = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _write_body(tmp_path)
    argv = [
        "sim",
        _four_unit_request(tmp_path),
        "--backend",
        "batch",
        "--hosts",
        "3",
        "-o",
        str(tmp_path / "out"),
        "--format",
        "json",
    ]
    unit_ids = [f"default/1.800V/{t}C" for t in range(4)]

    assert main([*argv, "--submit-only", "--max-units-per-job", "2"]) == 0
    manifest_path = json.loads(capsys.readouterr().out)["manifest_path"]
    identity = _identity(manifest_path)

    def attach(cap: str) -> tuple[int, str, str]:
        code = main([*argv, "--attach", manifest_path, "--max-units-per-job", cap])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    for _ in range(2):  # the collect, then the re-attach with the same flags
        code, out, _ = attach("2")
        assert code == 0
        assert [c["corner_id"] for c in json.loads(out)["corners"]] == unit_ids
        assert _identity(manifest_path) == identity

    before = open(manifest_path, "rb").read()
    calls = len(runner.calls)
    code, _, err = attach("4")

    assert code == 1
    error = json.loads(err[err.index("{") :])["error"]
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "differing request field(s): batch.max_units_per_job" in error["message"]
    assert open(manifest_path, "rb").read() == before
    assert len(runner.calls) == calls  # no job started, nothing read

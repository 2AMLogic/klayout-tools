"""Filename validation for corner-grid shard maps passed to klt sim --attach."""

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import _ceiling_request, _split_runner
from test_sim_batch_async import _attach_shards

_OTHER_BASENAMES = ["member.batch-shards.json", "Batch-Shards.json", "shards.json"]


@pytest.mark.parametrize("basename", _OTHER_BASENAMES)
def test_attach_refuses_a_shard_map_under_another_basename(
    tmp_path, monkeypatch, basename
):
    """Issue #8503: a shard map whose basename is not exactly
    `batch-shards.json` is refused with a code of its own (it used to be
    reported as a fingerprint mismatch) and a message naming the required
    basename, the offending one and the fix."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request = _ceiling_request(tmp_path)
    archive = tmp_path / "archive"
    archive.mkdir()
    wrong = archive / basename
    wrong.write_text(json.dumps({"hosts": 3, "fingerprint": "fp-async"}))

    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, request, str(wrong))

    message = str(err.value)
    assert err.value.code == sb.BATCH_SHARD_FILENAME_CODE
    assert message.startswith(f"--attach {wrong}: ")
    assert sb.BATCH_SHARDS_FILENAME in message
    assert f"(got {basename!r})" in message
    assert f"copy or rename it to {archive / sb.BATCH_SHARDS_FILENAME}" in message
    assert "job id" in message


def test_attach_basename_refusal_precedes_reading_the_map(tmp_path, monkeypatch):
    """A parent directory that does not exist gets the same filename refusal,
    not the "unreadable" one: the file is never opened."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request = _ceiling_request(tmp_path)
    missing = tmp_path / "does-not-exist" / "member.batch-shards.json"

    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, request, str(missing))

    assert err.value.code == sb.BATCH_SHARD_FILENAME_CODE
    assert str(missing) in str(err.value)


def test_attach_keeps_the_unreadable_refusal_for_a_correctly_named_map(
    tmp_path, monkeypatch
):
    """The control: the same bytes under the fixed name get past the basename
    check and fail on content with the code they always had."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request = _ceiling_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    named = artifacts / sb.BATCH_SHARDS_FILENAME
    named.write_text("{}", encoding="utf-8")

    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, request, str(named))

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert f"shard map {named} is unreadable" in str(err.value)

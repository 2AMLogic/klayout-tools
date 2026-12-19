"""Issue #9140: ``klt sim --attach <job id>`` on a deck list refuses a job
that was submitted from another deck list *before* anything under ``-o`` is
modified -- one shard of a split run, attached by its job id with the whole
request, used to remove its sibling shards' unit directories before failing
with ``attach_request_mismatch`` -- and ``--attach <shard map>`` re-installs a
``collected`` shard whose unit directories are gone from ``-o``.

Lives beside ``tests/test_sim_decks.py`` rather than inside it: that module
sits at its file-size ratchet ceiling, so the half of
``test_attach_with_changed_request_is_refused`` that lost data (a request
declaring decks the job did not run) is spelled out here. The fake fleet is
the same one (``test_sim_decks._FakeFleet``): no test here touches AWS, SSH
or S3.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

import test_sim_decks
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from test_sim_decks import _FakeFleet, batch_deck_request, write_stub_engine
from test_sim_decks_batch_split import _run, _submit_split

_MISMATCH = "attach_request_mismatch"
_UNTOUCHED = "refused before the output directory was modified"
_NOT_A_DECK_JOB = "not submitted from a deck-list request"
_DONE = {"state": "done", "exit_code": "0"}


def _tree(root: Path) -> dict[str, bytes]:
    """Every file under ``root`` with its bytes, by ``root``-relative name."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _install(monkeypatch, fleet: _FakeFleet) -> list[str]:
    """The async-flow fake fleet's call log: ``submit`` / ``launch`` /
    ``poll`` / ``collect``, in order."""
    return test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)


def _serve_submitted_request(monkeypatch, served) -> None:
    """Answer the ``aws s3 cp <job>/inputs/request.json -`` of an attach with
    ``served``; every other command keeps the fake fleet's answer."""
    inner = sb._run_subprocess

    def run(argv, timeout_s):
        if argv[-2].endswith("/inputs/request.json"):
            return served
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", run)


def _collected_trees(outdir: Path, ids: list[str]) -> None:
    """A collected unit tree per id under ``outdir``, as an earlier run
    leaves it."""
    for unit_id in ids:
        unit_dir = outdir / unit_id
        unit_dir.mkdir(parents=True)
        (unit_dir / "unit.json").write_text(
            json.dumps({"collected": unit_id}), encoding="utf-8"
        )


@pytest.fixture(
    params=[_DONE, {"state": "failed", "exit_code": "1"}], ids=["done", "failed"]
)
def fleet_with_report(request):
    """Both terminal paths can yield a complete, downloadable report."""
    return _FakeFleet(request.param)


class TestAttachRequestMismatch:
    """``--attach <job id>`` whose job was not submitted from this request."""

    def test_decks_the_job_did_not_run_keep_their_directories(
        self, tmp_path, monkeypatch
    ):
        """A request declaring one deck more than the job ran is refused
        before the job is polled: nothing is collected, and every unit
        directory under ``-o`` is the one the earlier run left."""
        write_stub_engine(tmp_path)
        calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
        request = batch_deck_request(tmp_path)
        submitted = _run(tmp_path, request, submit_only=True)
        calls.clear()
        request["decks"].append({**request["decks"][0], "id": "ff_27c"})
        outdir = tmp_path / "out"
        _collected_trees(outdir, [deck["id"] for deck in request["decks"]])
        before = _tree(outdir)

        with pytest.raises(SimError) as err:
            _run(tmp_path, request, attach_job_id=submitted["job_id"])

        assert err.value.code == _MISMATCH
        assert calls == []
        assert _tree(outdir) == before
        assert (outdir / "ff_27c" / "unit.json").is_file()
        assert (
            "ran decks ['tt_27c', 'ss_125c'] but this request declares "
            "['tt_27c', 'ss_125c', 'ff_27c']"
        ) in str(err.value)
        assert _UNTOUCHED in str(err.value)

    def test_one_shards_job_id_with_the_whole_request_leaves_its_siblings(
        self, tmp_path, monkeypatch
    ):
        """The reported case: a split run's shard job id attached with the
        request it was split from. The refusal names the shard's decks beside
        the request's, and nothing under ``-o`` changes -- not the sibling
        shards' unit trees, nor the shard map."""
        fleet, request = _submit_split(tmp_path, monkeypatch)
        outdir = tmp_path / "out"
        document = json.loads((outdir / sb.BATCH_SHARDS_FILENAME).read_text())
        assert [shard["state"] for shard in document["shards"]] == [
            "collected",
            "collected",
        ]
        siblings, attached = document["deck_slices"]
        job_id = document["shards"][1]["job_id"]
        before = _tree(outdir)
        assert {f"{unit_id}/unit.json" for unit_id in siblings} <= set(before)
        calls = _install(monkeypatch, fleet)

        with pytest.raises(SimError) as err:
            _run(tmp_path, request, attach_job_id=job_id, max_units_per_job=2)

        assert err.value.code == _MISMATCH
        assert calls == []
        assert _tree(outdir) == before
        assert (
            f"batch job {job_id!r} ran decks {attached} but this request declares "
            f"{siblings + attached}"
        ) in str(err.value)
        assert _UNTOUCHED in str(err.value)

    @pytest.mark.parametrize(
        ("served", "detail"),
        [
            pytest.param(
                fake_completed(
                    returncode=1,
                    stderr=(
                        "download failed: s3://fake-bucket/jobs/old/inputs/request.json"
                        " to [0-1] An error occurred (404) when calling the "
                        "HeadObject operation: Not Found"
                    ),
                ),
                "aws s3 cp (submitted request.json) failed (exit 1)",
                id="absent",
            ),
            pytest.param(
                fake_completed("{not json"), "is not valid JSON", id="not-json"
            ),
            pytest.param(
                fake_completed('["not", "an", "object"]'),
                _NOT_A_DECK_JOB,
                id="not-an-object",
            ),
            pytest.param(
                fake_completed(json.dumps({"netlist": "top.spice"})),
                _NOT_A_DECK_JOB,
                id="corner-job",
            ),
            pytest.param(
                fake_completed(json.dumps({"decks": [{"deck": "a.spice"}]})),
                _NOT_A_DECK_JOB,
                id="decks-without-ids",
            ),
        ],
    )
    def test_a_job_without_a_readable_deck_list_is_refused_before_the_poll(
        self, tmp_path, monkeypatch, served, detail
    ):
        """Which decks the job was submitted with is what stands between an
        attach and ``-o``: a job that cannot answer is refused like a
        transport failure, before any poll, and ``-o`` keeps its trees."""
        write_stub_engine(tmp_path)
        calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
        _serve_submitted_request(monkeypatch, served)
        outdir = tmp_path / "out"
        _collected_trees(outdir, ["tt_27c", "ss_125c"])
        before = _tree(outdir)

        with pytest.raises(SimError) as err:
            _run(tmp_path, batch_deck_request(tmp_path), attach_job_id="klt-sim-old")

        assert calls == []
        assert _tree(outdir) == before
        assert err.value.code is None
        assert str(err.value).startswith("batch backend failed: ")
        assert detail in str(err.value)
        assert "fake-bucket" not in str(err.value)

    def test_a_job_reporting_other_decks_than_it_was_submitted_with_is_refused(
        self, tmp_path, monkeypatch, fleet_with_report
    ):
        """A mismatch in a downloaded report leaves existing unit trees intact,
        including the tree of a deck that *does* appear in the report."""
        write_stub_engine(tmp_path)
        calls = _install(monkeypatch, fleet_with_report)
        declared = batch_deck_request(tmp_path)
        submitted = _run(tmp_path, declared, submit_only=True)
        calls.clear()
        declared["decks"][1]["id"] = "ff_27c"
        _serve_submitted_request(monkeypatch, fake_completed(json.dumps(declared)))
        outdir = tmp_path / "out"
        _collected_trees(outdir, ["tt_27c", "ff_27c"])
        before = _tree(outdir)

        with pytest.raises(SimError) as err:
            _run(tmp_path, declared, attach_job_id=submitted["job_id"])

        assert err.value.code == _MISMATCH
        assert calls == ["poll", "collect"]
        assert _tree(outdir) == before
        assert (
            "ran decks ['tt_27c', 'ss_125c'] but this request declares "
            "['tt_27c', 'ff_27c']"
        ) in str(err.value)
        assert _UNTOUCHED in str(err.value)

    def test_a_matching_attach_still_polls_and_collects(
        self, tmp_path, monkeypatch, fleet_with_report
    ):
        """The control: a job submitted from this very request is attached
        as before -- polled once, collected once, unit trees installed."""
        write_stub_engine(tmp_path)
        calls = _install(monkeypatch, fleet_with_report)
        request = batch_deck_request(tmp_path)
        submitted = _run(tmp_path, request, submit_only=True)
        calls.clear()
        outdir = tmp_path / "out"

        attached = _run(tmp_path, request, attach_job_id=submitted["job_id"])

        assert attached["status"] == "pass"
        assert calls == ["poll", "collect"]
        assert all(
            (outdir / unit["id"] / "unit.json").is_file() for unit in attached["units"]
        )


@pytest.mark.parametrize("gone", ["directory", "unit.json"])
def test_attach_shard_map_reinstalls_collected_units_missing_from_disk(
    tmp_path, monkeypatch, gone
):
    """``--attach <batch-shards.json>`` collects every shard again, whatever
    the map records: with a run whose shards are all ``collected`` but whose
    unit trees are gone from ``-o``, it re-installs every unit directory and
    its ``unit.json``."""
    _fleet, request = _submit_split(tmp_path, monkeypatch)
    outdir = tmp_path / "out"
    shard_map = json.loads((outdir / sb.BATCH_SHARDS_FILENAME).read_text())
    assert [shard["state"] for shard in shard_map["shards"]] == [
        "collected",
        "collected",
    ]
    ids = [deck["id"] for deck in request["decks"]]
    for unit_id in ids:
        if gone == "directory":
            shutil.rmtree(outdir / unit_id)
        else:
            os.remove(outdir / unit_id / "unit.json")
    assert not any((outdir / unit_id / "unit.json").exists() for unit_id in ids)

    report = _run(
        tmp_path,
        request,
        attach_job_id=str(outdir / sb.BATCH_SHARDS_FILENAME),
        max_units_per_job=2,
    )

    assert report["status"] == "pass"
    assert [unit["id"] for unit in report["units"]] == ids
    for unit_id in ids:
        assert (outdir / unit_id).is_dir()
        assert (outdir / unit_id / "unit.json").is_file()

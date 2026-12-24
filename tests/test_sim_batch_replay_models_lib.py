"""A finished ``batch`` run re-reported from its completion record gives the
same answer about its worker libraries as the report it repeats (issue #10653).

``batch-complete.json`` keeps this run's job blocks, but a corner that came
from ``checkpoint.json`` has its library only there, and a finishing run
deletes that file. Each test cuts a run off, finishes it with ``--resume`` and
resumes the finished run again, over the fake fleet of
``test_sim_batch_resume_models_lib.py``: no cloud call and no engine run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim_set
from test_sim_batch_resume_models_lib import (
    _FORMS,
    _IDS,
    _NEW,
    _OLD,
    _TEMPERATURES,
    _block,
    _client_install,
    _codes,
    _cut_off_run,
    _fake_fleet,
    _library,
    _outputs,
    _request,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_MODELS = _FORMS["pdk_relative"]


def _answer(block: dict) -> dict:
    """What a block says about each corner's library, without how many of the
    corners were reused: a replay reuses them all."""
    return {
        "status": block["status"],
        "reason": block.get("reason"),
        "libraries": [
            (library["runner_models_lib_sha256"], library["corner_ids"])
            for library in block["libraries"]
        ],
    }


def _assert_replays_repeat(run, submitted, artifacts, finished: dict) -> None:
    """Resume the finished run twice more: nothing is launched, and corners,
    libraries and diagnostics are those of the report that finished it. Twice,
    because a replay rewrites the record it read."""
    assert not (artifacts / "checkpoint.json").exists()
    assert finished["environment"]["resume"]["checkpoint_retained"] is False
    for _ in range(2):
        submitted.clear()
        replay = run()
        assert submitted == []
        assert _outputs(replay) == _outputs(finished)
        assert _answer(_block(replay)) == _answer(_block(finished))
        assert [library["reused"] for library in _block(replay)["libraries"]] == [
            len(library["corner_ids"]) for library in _block(finished)["libraries"]
        ]
        assert _codes(replay) == _codes(finished)


@pytest.mark.parametrize("hosts", [1, 2])
@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "changed"])
@pytest.mark.parametrize("resume", [False, True], ids=["map", "checkpoint"])
def test_replaying_the_finished_run_keeps_its_answer(
    tmp_path, monkeypatch, resume, changed, hosts
):
    """Whether the first two corners came from the retained shard map or from
    a checkpoint, and whether one job or a fleet finished the run."""
    run, image, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_MODELS, resume=resume
    )
    if changed:
        image.update(sha=_NEW, vout=0.75)

    finished = run(hosts=hosts)

    assert _answer(_block(finished)) == {
        "status": "mismatch" if changed else "match",
        "reason": None,
        "libraries": [(_OLD, _IDS[:2]), (_NEW, _IDS[2:])]
        if changed
        else [(_OLD, _IDS)],
    }
    assert _codes(finished) == (["resume_models_lib_mixed"] if changed else [])
    _assert_replays_repeat(run, submitted, artifacts, finished)


def test_replaying_keeps_the_libraries_of_a_resume_that_was_cut_off_too(
    tmp_path, monkeypatch
):
    """The first run wrote no checkpoint. The first resume harvests its two
    corners into one and is itself cut off, so from then on only the
    checkpoint knows the library they ran under."""
    run, image, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_MODELS
    )
    image.update(sha=_NEW, vout=0.75)

    run(fail=lambda ids: ids == _IDS[3:])

    checkpoint = json.loads((artifacts / "checkpoint.json").read_text())
    assert checkpoint["worker_models_lib_sha256"] == {
        **dict.fromkeys(_IDS[:2], _OLD),
        _IDS[2]: _NEW,
    }
    submitted.clear()
    finished = run()
    assert submitted == [_IDS[3:]]
    assert _block(finished)["libraries"] == [
        _library(_OLD, _IDS[:2], 2),
        _library(_NEW, _IDS[2:], 1),
    ]
    _assert_replays_repeat(run, submitted, artifacts, finished)


def test_replaying_blames_only_the_job_that_reported_no_hash(tmp_path, monkeypatch):
    """An older image that reports no hash finishes the run. The first two
    corners' library stays known, so only the other two are unidentified."""
    run, image, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_MODELS, resume=True
    )
    image.update(sha=None)

    finished = run()

    assert _answer(_block(finished)) == {
        "status": "not_comparable",
        "reason": "runner_hash_unavailable",
        "libraries": [(_OLD, _IDS[:2]), (None, _IDS[2:])],
    }
    _assert_replays_repeat(run, submitted, artifacts, finished)
    warning = _block(run())["warning"]
    assert f"2 corners ({_IDS[2]}, {_IDS[3]})" in warning
    assert _IDS[0] not in warning


def test_a_record_that_kept_no_libraries_is_reported_unverified(tmp_path, monkeypatch):
    """A completion record written before the libraries were kept is reused as
    before, and says it cannot tell instead of reading as a match."""
    run, _, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_MODELS, resume=True
    )
    run()
    path = artifacts / "batch-complete.json"
    record = json.loads(path.read_text())
    assert record.pop("worker_models_lib_sha256") == dict.fromkeys(_IDS, _OLD)
    path.write_text(json.dumps(record))
    submitted.clear()

    replay = run()

    assert submitted == []
    assert _answer(_block(replay)) == {
        "status": "not_comparable",
        "reason": "reused_identity_unavailable",
        "libraries": [(None, _IDS[:2]), (_OLD, _IDS[2:])],
    }
    assert _codes(replay) == ["resume_models_lib_unverified"]


def test_a_set_member_replays_its_answer(tmp_path, monkeypatch):
    """``run_sim_set`` resumes each member through the same record."""
    _client_install(tmp_path, monkeypatch)
    corners = {"process": ["tt"], "temperature_c": _TEMPERATURES}
    path = str(_request(tmp_path, models=_MODELS, corners=corners))
    image = {"sha": _OLD, "vout": 0.5}
    _, submitted, control = _fake_fleet(monkeypatch, image)
    control["fail"] = lambda ids: ids == _IDS[2:]

    def resume() -> dict:
        submitted.clear()
        envelope = sim_set.run_sim_set(
            [path], outdir=str(tmp_path / "out"), hosts=2, resume=True
        )
        return json.loads(Path(envelope["requests"][0]["report"]).read_text())

    resume()
    image.update(sha=_NEW, vout=0.75)
    finished = resume()
    assert sorted(sum(submitted, [])) == sorted(_IDS[2:])
    assert _block(finished)["status"] == "mismatch"

    replay = resume()

    assert submitted == []
    assert _answer(_block(replay)) == _answer(_block(finished))
    assert _codes(replay) == ["resume_models_lib_mixed"]

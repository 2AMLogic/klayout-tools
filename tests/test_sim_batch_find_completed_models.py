"""``klt sim --find-completed`` with ``options.stage_model_inputs`` (issue
#12097): the model files shipped with a job are part of its identity."""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_find_completed as finder
from test_sim_batch_find_completed import (
    _edit,
    _request,
    _submit,
    store,  # noqa: F401 -- fixture
)


def test_staged_model_inputs_are_part_of_the_identity(tmp_path, store):
    directory = tmp_path / "req"
    path = _request(directory)
    (directory / "models.lib").write_text(".lib tt\n.param k=1\n.endl\n")
    _edit(
        path,
        models={"lib": "models.lib"},
        corners__process=["tt"],
        options__stage_model_inputs=True,
    )
    _submit(path, tmp_path / "first")
    before = finder.find_completed(path)
    assert len(before["matches"]) == 1

    (directory / "models.lib").write_text(".lib tt\n.param k=2\n.endl\n")

    assert finder.find_completed(path)["matches"] == []


_SECTIONS = (
    '.lib tt\n.include "tt_inc.spice"\n.endl tt\n'
    '.lib ss\n.include "ss_inc.spice"\n.endl ss\n'
)


def _staged_models_request(directory: Path, library: str) -> str:
    path = _request(directory)
    (directory / "models.lib").write_text(library)
    _edit(
        path,
        models={"lib": "models.lib"},
        corners__process=["tt"],
        options__stage_model_inputs=True,
    )
    return path


def test_swapping_two_staged_model_dependencies_does_not_match(tmp_path, store):
    """The same files under other names: the selected section reads another."""
    directory = tmp_path / "req"
    path = _staged_models_request(directory, _SECTIONS)
    tt, ss = directory / "tt_inc.spice", directory / "ss_inc.spice"
    tt.write_text(".param r=1k\n")
    ss.write_text(".param r=2k\n")
    _submit(path, tmp_path / "first")
    assert len(finder.find_completed(path)["matches"]) == 1

    tt.write_text(".param r=2k\n")
    ss.write_text(".param r=1k\n")

    assert finder.find_completed(path)["matches"] == []


def test_staged_models_still_match_from_another_checkout(tmp_path, store):
    """The identity names staged files, never where this host keeps them."""
    paths = []
    for name in ("here", "there"):
        directory = tmp_path / name
        paths.append(_staged_models_request(directory, _SECTIONS))
        for include in ("tt_inc.spice", "ss_inc.spice"):
            (directory / include).write_text(".param r=1k\n")
    _submit(paths[0], tmp_path / "first")

    assert len(finder.find_completed(paths[1])["matches"]) == 1


@pytest.mark.parametrize("hosts", [1, 2])
def test_a_model_edited_during_submit_leaves_the_job_unidentified(
    tmp_path, store, monkeypatch, capsys, hosts
):
    """The upload reads the models again: a job that ships other bytes than the
    identity hashed must not be found by the old ones."""
    directory = tmp_path / "req"
    before, after = ".lib tt\n.param k=1\n.endl\n", ".lib tt\n.param k=2\n.endl\n"
    path = _staged_models_request(directory, before)
    allocate = sb.new_job_id

    def edit_then_allocate():
        (directory / "models.lib").write_text(after)
        return allocate()

    monkeypatch.setattr(sb, "new_job_id", edit_then_allocate)
    monkeypatch.setattr(
        "klayout_tools.sim_batch_async.new_job_id", edit_then_allocate, raising=False
    )
    jobs = _submit(path, tmp_path / "first", hosts=hosts)
    uploaded = [v for k, v in store.objects.items() if k.endswith("/models.lib")]
    assert uploaded == [after] * len(jobs)
    assert "a staged model file changed" in capsys.readouterr().err

    assert finder.find_completed(path)["matches"] == []
    (directory / "models.lib").write_text(before)
    assert finder.find_completed(path)["matches"] == []

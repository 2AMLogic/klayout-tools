"""How a request was cut or interrupted does not change what its slices
simulate (issue #12425): the init file ngspice reads, and the model includes
behind rows that ``--resume`` reuses.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from helpers.sim_slices import (
    SHARDS,
    UNITS,
    ids,
    install_engine,
    refused,
    run,
    save,
    stable,
    write_request,
)
from klayout_tools import sim, sim_slice_merge
from klayout_tools.sim_slice import UnitSlice

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution", "stub_sim_build"
)

_SINGLETONS = [(index, 1) for index in range(10)]


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """An ambient init file that rounds every result, on an idle host."""
    path = tmp_path / "home"
    path.mkdir()
    (path / ".spiceinit").write_text("set numdgt=2\n")
    monkeypatch.setenv("HOME", str(path))
    _load(monkeypatch, 0.0)
    return path


@pytest.fixture
def engine(monkeypatch):
    """The stub engine, which also obeys ``numdgt`` in the init file ngspice
    would read: the working directory's, else the home one."""
    stub = install_engine(monkeypatch)

    def rounded(cmd, *args, **kwargs):
        done = stub.run(cmd, *args, **kwargs)
        local = Path(kwargs["cwd"]) / ".spiceinit"
        ambient = Path(os.environ["HOME"]) / ".spiceinit"
        init = next((p.read_text() for p in (local, ambient) if p.is_file()), "")
        if "numdgt=2" in init:
            log = Path(cmd[cmd.index("-o") + 1])
            log.write_text(
                re.sub(r"(?<==  )\S+", lambda m: f"{float(m[0]):.2e}", log.read_text())
            )
        return done

    monkeypatch.setattr(sim.subprocess, "run", rounded)
    return stub


def _load(monkeypatch, value: float) -> None:
    monkeypatch.setattr(os, "getloadavg", lambda: (value, value, value))


def _cut(request: Path, name: str, units, **kwargs) -> list[str]:
    return [
        save(
            request.parent,
            f"{name}{start}.json",
            run(request, f"{name}{start}", UnitSlice(units=(start, count)), **kwargs),
        )
        for start, count in units
    ]


_POOL = {"backend": "local-parallel", "max_workers": 2}


@pytest.mark.parametrize(
    "units",
    [_SINGLETONS, [(0, 1), (1, 3), (4, 6)], [(0, 9), (9, 1)]],
    ids=["singletons", "mixed", "last-alone"],
)
def test_slice_size_does_not_change_the_init_file(tmp_path, home, engine, units):
    """A one-unit job has no second worker to share the CPU with, but the
    unsplit run pins its threads in an init file that replaces the home one."""
    request = write_request(tmp_path)
    full = run(request, "full", **_POOL)
    assert full["environment"]["ngspice_init"]["source"] == "thread_pin"
    paths = _cut(request, "s", units, **_POOL)
    merged = sim_slice_merge.merge_slices(str(request), paths[::-1])

    assert ids(merged) == UNITS
    assert [stable(c) for c in merged["corners"]] == [
        stable(c) for c in full["corners"]
    ]
    for key in ("status", "measurements", "metrics", "coverage"):
        assert merged[key] == full[key], key
    for key in ("ngspice_init", "threads_per_worker"):
        assert merged["environment"][key] == full["environment"][key], key


def test_declared_init_and_threads_still_win(tmp_path, home, engine):
    options = {"threads_per_worker": 3, "ngspice_init": ["set wnflag=1"]}
    request = write_request(tmp_path, options=options)
    report = run(request, "one", UnitSlice(units=(0, 1)), **_POOL)
    assert report["environment"]["threads_per_worker"] == 3
    assert report["environment"]["ngspice_init"]["lines"] == [
        "set num_threads=3",
        "set wnflag=1",
    ]


def test_unsliced_single_unit_run_keeps_the_home_file(tmp_path, home, engine):
    request = write_request(
        tmp_path, corners={"temperature_c": [27]}, models=None, monte_carlo=None
    )
    report = run(request, "one", **_POOL)
    assert report["environment"]["ngspice_init"]["source"] == "home"
    assert "threads_per_worker" not in report["environment"]


def test_jobs_that_read_different_home_files_are_refused(
    tmp_path, home, engine, monkeypatch
):
    """A ``local`` run is pinned on a busy host only, so two jobs of one request
    can read different init files. That matters only if there is a home file."""
    request = write_request(tmp_path)
    [first] = _cut(request, "idle", [(0, 5)])
    _load(monkeypatch, 1e6)
    [busy] = _cut(request, "busy", [(5, 5)])
    refused(request, [first, busy], "inconsistent_shards", 10, "busy5.json: read no")

    _load(monkeypatch, 0.0)
    (home / ".spiceinit").write_text("set numdgt=7\n")
    [other] = _cut(request, "other", [(5, 5)])
    refused(request, [first, other], "inconsistent_shards", 10, "other5.json: read")

    (home / ".spiceinit").unlink()
    [bare] = _cut(request, "bare", [(0, 5)])
    assert ids(sim_slice_merge.merge_slices(str(request), [bare, busy])) == UNITS


def test_damaged_init_record_names_the_field(tmp_path, home, engine):
    request = write_request(tmp_path)
    [whole] = _cut(request, "s", [(0, 10)])
    report = json.loads(Path(whole).read_text())
    report["environment"]["ngspice_init"] = "home"
    bad = save(tmp_path, "bad.json", report)
    refused(request, [bad], None, 1, r"bad.json: environment\.ngspice_init must be")


# --------------------------------------------------------------------------- #
# Resume
# --------------------------------------------------------------------------- #


def _interrupt_after(monkeypatch, engine, request, done: int, **kwargs) -> None:
    """Shard 0 of 3 (four units), stopped before unit ``done``."""
    answer = sim.subprocess.run
    engine.decks.clear()

    def interrupted(cmd, *args, **kwargs):
        if len(engine.decks) == done:
            raise KeyboardInterrupt
        return answer(cmd, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sim.subprocess, "run", interrupted)
        with pytest.raises(KeyboardInterrupt):
            run(request, "job", SHARDS[0], resume=True, **kwargs)
    engine.decks.clear()


def _leave(files: Path, home: Path) -> None:
    pass


def _edit_include(files: Path, home: Path) -> None:
    (files / "leaf.inc").write_text(".param rload=4000\n")


def _edit_home(files: Path, home: Path) -> None:
    (home / ".spiceinit").write_text("set numdgt=7\n")


@pytest.mark.parametrize(
    ("edit", "reused"),
    [(_leave, 3), (_edit_include, 0), (_edit_home, 0)],
    ids=["unchanged", "model-include", "home-init"],
)
def test_resumed_slice_reuses_rows_of_the_same_files_only(
    tmp_path, home, engine, monkeypatch, edit, reused
):
    """Neither file is named by the request or digested by the run fingerprint."""
    request = write_request(tmp_path)
    (tmp_path / "corner.lib").write_text(".lib tt\n.include dev.inc\n.endl tt\n")
    (tmp_path / "dev.inc").write_text(".include leaf.inc\n")
    (tmp_path / "leaf.inc").write_text(".param rload=1000\n")
    _interrupt_after(monkeypatch, engine, request, 3)
    edit(tmp_path, home)

    resumed = run(request, "job", SHARDS[0], resume=True)
    assert len(engine.decks) == 4 - reused
    assert resumed["environment"]["resume"]["resumed_corners"] == reused
    fresh = run(request, "fresh", SHARDS[0])
    assert [stable(c) for c in resumed["corners"]] == [
        stable(c) for c in fresh["corners"]
    ]
    # Every row ran with the observed files, so the merge can compare them.
    for key in ("model_library_closure", "ngspice_init"):
        assert resumed["environment"][key] == fresh["environment"][key], key
    [[entry]] = resumed["environment"]["model_library_closure"]
    assert sorted(entry["files"]) == ["dev.inc", "leaf.inc"]


def test_include_edited_after_a_resumed_slice_is_refused_at_merge(
    tmp_path, home, engine, monkeypatch
):
    request = write_request(tmp_path)
    (tmp_path / "corner.lib").write_text(".lib tt\n.include leaf.inc\n.endl tt\n")
    (tmp_path / "leaf.inc").write_text(".param rload=1000\n")
    _interrupt_after(monkeypatch, engine, request, 3)
    first = save(tmp_path, "first.json", run(request, "job", SHARDS[0], resume=True))
    _edit_include(tmp_path, home)
    rest = _cut(request, "rest", [(4, 6)])
    refused(request, [first, *rest], "inconsistent_shards", 10, "models.lib dependency")


def test_last_unit_of_a_resumed_slice_keeps_the_pin(
    tmp_path, home, engine, monkeypatch
):
    """One unit is left to dispatch, as in a one-unit slice."""
    request = write_request(tmp_path)
    full = run(request, "full", **_POOL)
    _load(monkeypatch, 1e6)  # pins the sequential first attempt
    _interrupt_after(monkeypatch, engine, request, 3)
    _load(monkeypatch, 0.0)
    resumed = run(request, "job", SHARDS[0], resume=True, **_POOL)
    assert len(engine.decks) == 1
    assert resumed["environment"]["resume"]["resumed_corners"] == 3
    assert resumed["environment"]["ngspice_init"]["source"] == "thread_pin"
    assert [stable(c) for c in resumed["corners"]] == [
        stable(c) for c in full["corners"][:4]
    ]


def test_rows_that_read_the_home_file_do_not_join_pinned_ones(
    tmp_path, home, engine, monkeypatch
):
    request = write_request(tmp_path)
    full = run(request, "full", **_POOL)
    _interrupt_after(monkeypatch, engine, request, 3)
    resumed = run(request, "job", SHARDS[0], resume=True, **_POOL)
    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert [stable(c) for c in resumed["corners"]] == [
        stable(c) for c in full["corners"][:4]
    ]

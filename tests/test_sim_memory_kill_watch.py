"""``sim_memory_kill.Watch``: both ``oom_kill`` samples of one engine run come
from the same counter file (issue #8357, review of PR #8458).

An ancestor cgroup's ``memory.events`` counts its descendants' kills too, so
a leaf whose file turns unreadable mid-run must never hand the comparison its
parent's larger count. The fixtures are the reviewer's: a leaf and a parent,
both ordinary files under ``tmp_path``.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_memory_cap as mc
from klayout_tools import sim_memory_kill as mk
from test_sim_memory_kill import (
    DECLARED,
    KERNEL,
    OVERSIZED_MB,
    POOL_1,
    TODAY,
    _context,
    _engine_killed,
    _events,
    _install_cgroup,
    _meminfo,
    _request,
    _stub_killed_run,
)


def _during_engine(monkeypatch, action):
    """Run ``action`` when the (already stubbed) engine itself launches."""
    inner = sim.subprocess.run

    def run(cmd, *args, **kwargs):
        if "-o" in cmd:
            action()
        return inner(cmd, *args, **kwargs)

    monkeypatch.setattr(sim.subprocess, "run", run)


def _leaf_and_parent(tmp_path, monkeypatch, *, leaf=2, parent=19):
    """A fake cgroup whose leaf and parent both carry ``oom_kill``; the
    parent's count includes its descendants', so it is the larger."""
    leaf_file = _install_cgroup(tmp_path, monkeypatch, oom_kill=leaf)
    parent_file = leaf_file.parent.parent / mk.V2_EVENTS_NAME
    parent_file.write_text(_events(parent))
    return leaf_file, parent_file


def test_watch_reports_the_delta_of_one_file(tmp_path, monkeypatch):
    leaf, _ = _leaf_and_parent(tmp_path, monkeypatch)
    watch = mk.Watch(_context())
    leaf.write_text(_events(3))
    watch.stop("SIGKILL")
    assert watch.report is not None and watch.report.basis == KERNEL
    assert watch.report.oom_kill_delta == 1


def test_watch_flat_leaf_beside_a_larger_parent_is_generic(tmp_path, monkeypatch):
    _leaf_and_parent(tmp_path, monkeypatch)
    watch = mk.Watch(_context())
    watch.stop("SIGKILL")
    assert watch.report is None


def test_watch_never_compares_the_leaf_with_its_parent(tmp_path, monkeypatch):
    """The first reading chose the leaf; the leaf then turns unreadable while
    the parent still reads 19. Re-reading "the nearest readable counter"
    would report 19 - 2 = 17 kills when neither file's content changed."""
    leaf, _ = _leaf_and_parent(tmp_path, monkeypatch)
    watch = mk.Watch(_context())
    leaf.unlink()
    watch.stop("SIGKILL")
    assert watch.report is None


def test_watch_falls_through_to_the_footprint_when_its_file_is_gone(
    tmp_path, monkeypatch
):
    leaf, _ = _leaf_and_parent(tmp_path, monkeypatch)
    watch = mk.Watch(_context(mem_per_worker_mb=OVERSIZED_MB))
    leaf.unlink()
    watch.stop("SIGKILL")
    assert watch.report is not None and watch.report.basis == DECLARED


def test_watch_keeps_the_ancestor_it_started_on(tmp_path, monkeypatch):
    """No leaf file at the first reading: the parent is the counter, and it
    stays the counter for the second reading."""
    leaf, parent = _leaf_and_parent(tmp_path, monkeypatch, parent=5)
    leaf.unlink()
    watch = mk.Watch(_context())
    parent.write_text(_events(6))
    watch.stop("SIGKILL")
    assert watch.report is not None and watch.report.oom_kill_delta == 1


def test_watch_without_a_counter_has_no_report(tmp_path, monkeypatch):
    absent = str(tmp_path / "absent")
    for name in ("CGROUP_PROC_PATH", "CGROUP_MOUNT", "V1_OOM_CONTROL_PATH"):
        monkeypatch.setattr(mk, name, absent)
    watch = mk.Watch(_context())
    watch.stop("SIGKILL")
    assert watch.report is None
    assert mk.corner_field(watch.report) == {}


def test_watch_builds_the_engine_killed_diagnostic(tmp_path, monkeypatch):
    leaf, _ = _leaf_and_parent(tmp_path, monkeypatch)
    watch = mk.Watch(_context())
    watch.stop("SIGKILL")
    assert watch.engine_killed("ngspice", "; last output:\nboom") == {
        "severity": "error",
        "code": "engine_killed",
        "message": TODAY + POOL_1 + "; last output:\nboom",
    }


@pytest.mark.parametrize(
    ("leaf_goes_away", "options", "basis"),
    [
        (False, None, None),  # leaf flat at 2, parent flat at 19: generic
        (True, None, None),  # leaf unreadable, parent flat at 19: still generic
        (True, {"mem_per_worker_mb": OVERSIZED_MB}, DECLARED),
    ],
)
def test_run_sim_never_reads_a_parents_count_as_the_leafs_delta(
    tmp_path, monkeypatch, leaf_goes_away, options, basis
):
    """The leaf's own ``memory.events`` is unreadable by the second sample
    while its parent (count 19, including its descendants') still reads: the
    ``oom_kill`` delta is never taken across the two files, so no OOM kill is
    reported -- the declared footprint or the generic message applies."""
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    leaf, _ = _leaf_and_parent(tmp_path, monkeypatch)
    request = _request(tmp_path, options=options)
    _stub_killed_run(monkeypatch, returncode=-9)
    if leaf_goes_away:
        _during_engine(monkeypatch, lambda: leaf.rename(leaf.with_name("moved")))
    (corner,) = sim.run_sim(request)["corners"]
    message = _engine_killed(corner)["message"]
    assert "oom_kill counter rose" not in message
    if basis is None:
        assert "memory_kill" not in corner
        assert message.startswith(TODAY + POOL_1)
    else:
        assert corner["memory_kill"]["basis"] == basis
        assert "oom_kill_delta" not in corner["memory_kill"]

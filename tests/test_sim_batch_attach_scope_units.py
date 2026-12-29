"""The attach unit-scope rules on hand-built rows (issue #11633); split from
test_sim_batch_shard_job_attach.py, which is at the file-size limit."""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch_attach_scope as scope
from klayout_tools.sim_batch_reattach import following


def _unit(temp, **kwargs):
    return sim.CornerPoint(None, {}, float(temp), **kwargs)


def _row(point):
    return {
        "corner_id": f"worker-{point.temperature_c}",
        "process": point.process,
        "supply_v": point.supply_v,
        "temperature_c": point.temperature_c,
        "monte_carlo": None,
    }


def test_a_row_without_the_axes_identifies_no_unit():
    assert scope.same_unit({"corner_id": "default/novdd/0C"}, _unit(0)) is False


@pytest.mark.parametrize("require_ids", [False, True], ids=["standalone", "joined"])
def test_a_followed_job_naming_only_some_requested_ids_is_refused(require_ids):
    """A ``--resume`` may read a standalone job's own spelling of every id,
    but a report naming one requested id and not another is no such report:
    an equal row count must not pass another corner's row for the missing
    unit."""
    points = [_unit(0), _unit(1)]
    named = dict(_row(points[0]), corner_id=points[0].corner_id)

    with following("job", {}, require_corner_ids=require_ids):
        problem = scope.report_scope_problem("job", [named, _row(_unit(9))], points)

    first_missing = points[1].corner_id
    expected = f"has no result for 1 of 2 requested corner(s), first {first_missing!r}"
    assert problem == expected


def test_a_followed_standalone_job_may_respell_every_id():
    points = [_unit(0), _unit(1)]

    with following("job", {}, require_corner_ids=False):
        problem = scope.report_scope_problem("job", [_row(p) for p in points], points)

    assert problem is None


def test_units_that_are_no_contiguous_run_are_still_said_aloud(tmp_path, capsys):
    """A resumed shard map's job can be sent units that are no slice of the
    request; the narrowing is recorded without an offset."""
    points = [_unit(temp) for temp in range(4)]

    scope.note_shard_scope("job", points, [points[2], points[0]], str(tmp_path))

    assert "not one contiguous run of the request" in capsys.readouterr().err
    assert scope.shard_environment("job", {})["shard"] == {
        "unit_start": None,
        "unit_count": 2,
        "request_unit_count": 4,
    }


def test_a_shards_scope_is_found_by_unit_id_not_object(tmp_path, capsys):
    """Rebuilt copies of a shard's points are still its slice of the request,
    so the narrowing is still said aloud."""
    points = [_unit(temp) for temp in range(4)]

    scope.note_shard_scope("job", points, [_unit(2), _unit(3)], str(tmp_path))

    assert "narrows this request's 4 units" in capsys.readouterr().err
    assert scope.shard_environment("job", {})["shard"]["unit_start"] == 2

"""The attach unit-scope rules on hand-built rows (issue #11633); split from
test_sim_batch_shard_job_attach.py, which is at the file-size limit."""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch_attach_scope as scope
from klayout_tools.sim_batch_reattach import following
from klayout_tools.sim_corner_report import monte_carlo_report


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


def _sample(index=3, process_seed=2, injected=None, temp=27):
    seed = {"rndseed": 1, "process_seed": process_seed, "mismatch_seed": 3}
    return _unit(temp, sample_index=index, mc_seed=seed, mc_injected=injected)


@pytest.mark.parametrize(
    ("measured", "deferred_admits"),
    [
        (_sample(process_seed=9), True),
        # Injected draws are taken from the seeds, so they differ with them.
        (_sample(process_seed=9, injected=[{"name": "m1", "value": 1.0}]), True),
        (_sample(injected=[{"name": "m1", "value": 1.0}]), False),
        (_sample(index=4, process_seed=9), False),
        (_sample(process_seed=9, temp=28), False),
    ],
    ids=["seeds", "seeds-and-draws", "draws-only", "another-sample", "another-temp"],
)
def test_only_the_drawn_seeds_are_left_to_an_adopted_maps_check(
    measured, deferred_admits
):
    requested = _sample()
    row = _row(measured)
    row["corner_id"] = requested.corner_id
    row["monte_carlo"] = monte_carlo_report(measured)

    assert not scope.same_unit(row, requested)
    assert scope.same_unit(row, requested, seeds_deferred=True) is deferred_admits
    with scope.direct_attach_scope(lambda points, environment: None):
        problem = scope.report_scope_problem("job", [row], [requested])
    # The row is in the report, so it is not described as a missing result.
    assert problem == (
        "has a row that does not match its requested unit's coordinates for "
        f"1 of 1 requested corner(s), first {requested.corner_id!r}"
    )

"""Tests for running one unit slice of a ``klt sim`` request (issue #12425):
``klt sim --shard``/``--units`` and :mod:`klayout_tools.sim_slice`.

They drive the real :func:`klayout_tools.sim.run_sim` with the stubbed
``ngspice`` of ``tests/helpers/sim_slices.py`` (no binary required).
``tests/test_sim_slice_merge.py`` covers recombining the saved slices.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from helpers.sim_slices import (
    MIDDLE,
    SHARDS,
    UNITS,
    ids,
    install_engine,
    run,
    stable,
    write_request,
)
from klayout_tools import sim, sim_remote, sim_slice
from klayout_tools.cli import main
from klayout_tools.sim_corner_point import CornerPoint
from klayout_tools.sim_slice import UnitSlice

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


@pytest.fixture
def engine(monkeypatch):
    return install_engine(monkeypatch)


# --------------------------------------------------------------------------- #
# The selection
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("total", range(1, 14))
@pytest.mark.parametrize("shards", range(1, 8))
def test_shard_bounds_are_the_hosts_partition(total, shards):
    """``--shard I/N`` is shard ``I`` of what ``--hosts N`` runs."""
    units = list(range(total))
    start = 0
    for index, expected in enumerate(sim_remote._shard_corner_points(units, shards)):
        selection = UnitSlice(shard=(index, shards))
        if not expected:
            with pytest.raises(sim.SimError, match="selects no unit"):
                selection.bounds(total)
            continue
        assert selection.bounds(total) == (start, len(expected))
        start += len(expected)


@pytest.mark.parametrize(
    ("shard", "units", "expected"),
    [
        ("1/3", None, UnitSlice(shard=(1, 3))),
        (None, "4:3", UnitSlice(units=(4, 3))),
        (None, None, None),
    ],
)
def test_parse_reads_both_spellings(shard, units, expected):
    assert sim_slice.parse(shard, units) == expected


@pytest.mark.parametrize(
    ("shard", "units"),
    [
        ("1/3", "4:3"),  # two selections
        ("1", None),
        ("1/3/2", None),
        ("a/3", None),
        ("-1/3", None),
        ("1/ 3", None),
        ("3/3", None),  # zero-based: the last shard of three is 2
        ("0/0", None),
        ("9" * 19 + "/3", None),
        (None, "4"),
        (None, "4:0"),
        (None, "4:-1"),
        (None, "4/3"),
        (None, "１:３"),
    ],
)
def test_malformed_selection_is_a_usage_error(shard, units):
    with pytest.raises(sim_slice.SliceUsageError):
        sim_slice.parse(shard, units)


@pytest.mark.parametrize(
    "fields", [{}, {"shard": (0, 2), "units": (0, 1)}, {"units": (True, 1)}]
)
def test_a_selection_is_exactly_one_integer_pair(fields):
    with pytest.raises(sim_slice.SliceUsageError):
        UnitSlice(**fields)


# --------------------------------------------------------------------------- #
# Running one slice
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
@pytest.mark.parametrize(
    "selection", [UnitSlice(shard=(1, 3)), UnitSlice(units=(4, 3))], ids=str
)
def test_middle_slice_runs_only_its_units(tmp_path, engine, backend, selection):
    request = write_request(tmp_path)
    report = run(request, "middle", selection, backend)

    assert ids(report) == MIDDLE
    assert len(engine.decks) == 3
    assert report["corner_count"] == 3
    block = report["environment"]["slice"]
    assert (block["offset"], block["count"], block["total"]) == (4, 3, 10)
    shard = {key: block[key] for key in block if key.startswith("shard_")}
    assert shard == (
        {"shard_index": 1, "shard_count": 3} if selection.shard is not None else {}
    )


def test_slice_rows_and_identity_are_the_unsplit_runs(tmp_path, engine):
    request = write_request(tmp_path)
    full = run(request, "full")
    assert ids(full) == UNITS
    assert "slice" not in full["environment"]

    digests = set()
    for index, shard in enumerate(SHARDS):
        report = run(request, f"slice{index}", shard)
        environment = report["environment"]
        offset, count = shard.bounds(10)
        assert environment["slice"]["offset"] == offset
        assert (
            environment["request_identity"] == full["environment"]["request_identity"]
        )
        assert environment["monte_carlo"] == full["environment"]["monte_carlo"]
        digests.add(environment["slice"]["expansion_sha256"])
        assert [stable(c) for c in report["corners"]] == [
            stable(c) for c in full["corners"][offset : offset + count]
        ]
    assert len(digests) == 1
    # The second corner's samples keep their own indices: no restart at /mc0.
    assert full["corners"][5]["monte_carlo"]["sample_index"] == 0
    assert (
        full["corners"][4]["monte_carlo"]["seed"]
        != (full["corners"][5]["monte_carlo"]["seed"])
    )


def test_hosts_sharding_is_unchanged(tmp_path, engine):
    request = write_request(tmp_path)
    full = run(request, "full")
    fleet = run(request, "fleet", hosts=3)
    assert [stable(c) for c in fleet["corners"]] == [stable(c) for c in full["corners"]]
    assert fleet["measurements"] == full["measurements"]
    assert "slice" not in fleet["environment"]


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        (UnitSlice(units=(8, 3)), "out of bounds"),
        (UnitSlice(units=(10, 1)), "out of bounds"),
        (UnitSlice(shard=(10, 11)), "selects no unit"),
    ],
)
def test_out_of_bounds_selection_fails_before_simulation(
    tmp_path, engine, selection, message
):
    with pytest.raises(sim.SimError, match=message):
        run(write_request(tmp_path), "out", selection)
    assert engine.decks == []


def test_dry_run_plans_the_slice(tmp_path, engine):
    plan = run(write_request(tmp_path), "plan", UnitSlice(shard=(1, 3)), dry_run=True)
    assert [unit["corner_id"] for unit in plan["units"]] == MIDDLE
    assert plan["slice"]["offset"] == 4
    assert plan["slice"]["total"] == 10
    assert engine.decks == []
    assert "slice" not in run(write_request(tmp_path), "whole", dry_run=True)


def test_a_slice_can_be_sub_sharded_in_process(tmp_path, engine):
    request = write_request(tmp_path)
    plain = run(request, "plain", SHARDS[0])
    fleet = run(request, "fleet", SHARDS[0], hosts=2)
    assert [stable(c) for c in fleet["corners"]] == [
        stable(c) for c in plain["corners"]
    ]
    assert fleet["environment"]["slice"] == plain["environment"]["slice"]


@pytest.mark.usefixtures("stub_sim_build")
def test_an_interrupted_slice_resumes_its_own_units(tmp_path, engine, monkeypatch):
    request = write_request(tmp_path)
    plain = run(request, "plain", SHARDS[0])
    engine.decks.clear()

    def interrupted(cmd, *args, **kwargs):
        if len(engine.decks) == 2:
            raise KeyboardInterrupt
        return engine.run(cmd, *args, **kwargs)

    monkeypatch.setattr(sim.subprocess, "run", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(request, "job", SHARDS[0], resume=True)
    monkeypatch.setattr(sim.subprocess, "run", engine.run)
    engine.decks.clear()

    resumed = run(request, "job", SHARDS[0], resume=True)
    # The two units the first attempt finished are reused, not run again.
    assert len(engine.decks) == 2
    assert resumed["environment"]["resume"]["resumed_corners"] == 2
    assert resumed["environment"]["slice"] == plain["environment"]["slice"]
    assert [stable(c) for c in resumed["corners"]] == [
        stable(c) for c in plain["corners"]
    ]
    # Another slice in the same directory does not pick that checkpoint up.
    engine.decks.clear()
    other = run(request, "job", SHARDS[1], resume=True)
    assert len(engine.decks) == 3
    assert ids(other) == MIDDLE


def _resolved(**fields):
    base = {"backend": "local", "measurements_spec": [], "request": {}}
    return SimpleNamespace(**{**base, **fields})


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"backend": "batch"}, "pass --backend local"),
        ({"backend": "batch-service"}, "pass --backend local"),
        ({"backend": "remote"}, "pass --backend local"),
        (
            {"measurements_spec": [{"name": "rng", "derive": {"from": "vout"}}]},
            "cross-corner derive",
        ),
        ({"request": {"mismatch_sensitivity": {}}}, "mismatch_sensitivity"),
    ],
)
def test_requests_that_reduce_every_unit_are_not_sliced(fields, message):
    with pytest.raises(sim.SimError, match=message):
        sim_slice.apply(UnitSlice(units=(0, 1)), _resolved(**fields), [1, 2])


def test_no_selection_leaves_the_units_alone():
    points = [object(), object()]
    assert sim_slice.apply(None, _resolved(backend="batch"), points) == (points, {})


#: One other value per :class:`CornerPoint` field a unit's deck is written from.
_OTHER = {
    "process": "ss",
    "process_sections": ["ss", "res"],
    "process_section_libs": ["mos.lib", None],
    "supply_v": {"vddio": 1.0},
    "temperature_c": 85.0,
    "params": {"cl": 2},
    "nodeset": {"out": 0.5},
    "initial_conditions": {"out": 0.5},
    "analysis_args": "1n 2u",
    "options": {"reltol": 1e-4},
    "sample_index": 1,
    "mc_seed": {"rndseed": 2},
    "variant": "low",
    "mc_injected": [{"name": "dvt", "value": 0.1}],
    "supply_waveforms": ("vdd",),
}
#: Paths this host resolved, which another host may spell differently.
_HOST_PATHS = {"process_section_libs_resolved", "param_file"}


def test_expansion_digest_covers_every_field_of_a_unit():
    """A field added to ``CornerPoint`` has to be placed here: two expansions
    that differ in it are different runs, or it is this host's own detail."""
    assert set(_OTHER) | _HOST_PATHS == set(CornerPoint.__slots__)
    base = {
        "process": "typ",
        "process_sections": ["tt", "res"],
        "supply_v": {"vdd": 1.0},
        "temperature_c": 27.0,
        "sample_index": 0,
        "mc_seed": {"rndseed": 1},
    }
    digests = {
        sim_slice.expansion_sha256([CornerPoint(**{**base, **change})])
        for change in ({}, *({name: value} for name, value in _OTHER.items()))
    }
    assert len(digests) == 1 + len(_OTHER)
    here = CornerPoint(**base, process_section_libs_resolved=["/here/mos.lib", None])
    here.param_file = "/here/params.inc"
    assert sim_slice.expansion_sha256([here]) in digests


def test_deck_list_request_refuses_a_slice(tmp_path, engine):
    deck = tmp_path / "a.cir"
    deck.write_text("* deck\n.end\n")
    request = tmp_path / "decks.json"
    request.write_text(json.dumps({"decks": [{"id": "a", "deck": "a.cir"}]}))
    with pytest.raises(sim.SimError, match="only applies to corner requests"):
        run(request, "decks", UnitSlice(units=(0, 1)))
    assert engine.decks == []


# --------------------------------------------------------------------------- #
# The command line
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "flags",
    [
        ["--shard", "1/3", "--units", "4:3"],
        ["--shard", "three"],
        ["--units", "4"],
        ["--shard", "3/3"],
        ["--shard", "1/3", "--submit-only"],
        ["--units", "4:3", "--op-lint"],
        ["--units", "4:3", "--attach", "job-1"],
    ],
)
def test_cli_selection_misuse_is_a_usage_error(tmp_path, engine, capsys, flags):
    request = str(write_request(tmp_path))
    assert main(["sim", request, "--backend", "local", *flags, "--format", "json"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["command"] == "sim"
    assert engine.decks == []


def test_cli_text_report_says_it_is_a_slice(tmp_path, engine, capsys):
    request = str(write_request(tmp_path))
    run_args = ["sim", request, "--backend", "local", "-o", str(tmp_path / "out")]
    assert main([*run_args, "--shard", "1/3"]) == 0
    assert "slice: units 4-6 of 10 (shard 1/3)" in capsys.readouterr().out
    assert main([*run_args, "--units", "4:3"]) == 0
    assert "slice: units 4-6 of 10;" in capsys.readouterr().out
    assert main(run_args) == 3
    assert "slice:" not in capsys.readouterr().out


def test_cli_batch_set_refuses_a_slice(tmp_path, engine, capsys):
    request = str(write_request(tmp_path))
    assert (
        main(["sim", "--batch-set", request, "--shard", "0/2", "--format", "json"]) == 2
    )
    assert "--batch-set" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_cli_out_of_bounds_selection_exits_before_running(tmp_path, engine, capsys):
    request = str(write_request(tmp_path))
    run = ["sim", request, "--backend", "local", "--format", "json"]
    assert main([*run, "--units", "9:2"]) == 1
    assert "out of bounds" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert engine.decks == []

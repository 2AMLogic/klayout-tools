"""``klt sim --corner``: named units of a plain run (issue #12548).

A plain ``klt sim request.json --corner ID`` selects units by the
``units[].corner_id`` values ``--dry-run`` lists, after the request's own
expansion, so a selected row is the unrestricted sweep's own row -- same id,
``params``, sample index and seeds, same deterministic measurement -- without
a derived request. An unknown or excluded id is refused before any unit
runs, a one-unit probe under the ``batch`` host default stays local, and the
report says ``N of M`` so a probe never reads as the grid's verdict.

Unit tests stub ``subprocess.run`` (no real ngspice). The backends, sharding,
resume and the batch route live in ``tests/test_sim_unit_select_backends.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_regrade, sim_slice, sim_unit_select
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_netlist_identity import request_identity

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

#: The issue's grid: 2 processes x 2 supplies x 2 temperatures = 8 units.
_CORNERS = {
    "process": ["tt", "ss"],
    "supply_v": {"vdd": [1.62, 1.98]},
    "temperature_c": [-40, 125],
}
_FIRST = "tt/1.620V/-40C"
_SECOND = "ss/1.980V/125C"


def _request(
    tmp_path: Path, *, corners: dict | None = None, body: str | None = None, **extra
) -> Path:
    (tmp_path / "corner.lib").write_text(
        ".lib tt\n.param corner_scale=1.0\n.endl tt\n"
        ".lib ss\n.param corner_scale=1.15\n.endl ss\n"
    )
    (tmp_path / "body.spice").write_text(
        body or "Vdd vdd 0 DC 1.8\nR1 vdd out {1k*corner_scale}\nR2 out 0 1k\n"
    )
    request = {
        "netlist": "body.spice",
        "models": {"lib": "corner.lib"},
        "analysis": {"kind": "op", "args": ""},
        "corners": corners or _CORNERS,
        "measurements": [
            {"name": "vout", "expr": "v(out)", "unit": "V", "limits": {"min": 0.5}}
        ],
        **extra,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def _stub_engine(monkeypatch, runs: list[tuple[float, int]] | None = None) -> None:
    """Fake ngspice: records each dispatched ``(vdd, temperature)`` and prints
    a measurement that depends on both, as a deterministic solve would."""

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "--version" in cmd:
            return fake_completed("** ngspice-99\n")
        deck = Path(cmd[2]).read_text()
        vdd = float(re.search(r"alter vdd=([0-9.]+)", deck).group(1))
        temp = int(float(re.search(r"\.temp (-?\d+(?:\.\d+)?)", deck).group(1)))
        if runs is not None:
            runs.append((vdd, temp))
        log = Path(cmd[cmd.index("-o") + 1])
        log.write_text(f"No. of Data Rows : 1\nvout = {vdd / 2 + temp / 1000:.6e}\n")
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def _no_engine(monkeypatch, launched: list) -> None:
    def boom(*args, **kwargs):  # pragma: no cover - must not run
        launched.append(args)
        raise AssertionError("engine launched")

    monkeypatch.setattr(sim.subprocess, "run", boom)


def _dry_units(path: Path, **kwargs) -> list[dict]:
    return sim.run_sim(str(path), dry_run=True, **kwargs)["units"]


# --------------------------------------------------------------------------- #
# The selection: dry run, dispatch, and the rows it produces
# --------------------------------------------------------------------------- #


def test_selected_dry_run_lists_only_the_named_units(tmp_path):
    path = _request(tmp_path)
    full = _dry_units(path)
    assert len(full) == 8 and "unit_selection" not in sim.run_sim(
        str(path), dry_run=True
    )

    preview = sim.run_sim(str(path), dry_run=True, select_corner_ids=[_SECOND, _FIRST])

    assert [u["corner_id"] for u in preview["units"]] == [_SECOND, _FIRST]
    assert preview["unit_count"] == 2
    assert preview["unit_selection"] == {
        "selected_corner_ids": [_SECOND, _FIRST],
        "expanded_unit_count": 8,
    }
    # The listed rows are the full run's own rows, by identity.
    by_id = {u["corner_id"]: u for u in full}
    assert preview["units"] == [by_id[_SECOND], by_id[_FIRST]]


def test_selected_units_dispatch_once_each_and_match_the_full_run(
    tmp_path, monkeypatch
):
    runs: list[tuple[float, int]] = []
    _stub_engine(monkeypatch, runs)
    path = _request(tmp_path)
    full = sim.run_sim(str(path), backend="local", artifacts_dir=str(tmp_path / "full"))
    assert len(runs) == 8
    runs.clear()

    report = sim.run_sim(
        str(path),
        backend="local",
        artifacts_dir=str(tmp_path / "probe"),
        select_corner_ids=[_FIRST, _SECOND],
    )

    # Only those two units, once each, in selection order.
    assert runs == [(1.62, -40), (1.98, 125)]
    assert [c["corner_id"] for c in report["corners"]] == [_FIRST, _SECOND]
    # Each selected row is the full run's row, bar timing and artifact paths.
    full_rows = {c["corner_id"]: c for c in full["corners"]}
    for corner in report["corners"]:
        reference = full_rows[corner["corner_id"]]
        for key in ("status", "process", "supply_v", "temperature_c", "measurements"):
            assert corner[key] == reference[key], key
    # The counts and the verdict cover the selected units alone.
    assert report["status"] == "pass"
    assert report["corner_count"] == 2
    assert report["coverage"]["corners_simulated"] == 2
    assert (report["passed"], report["failed"], report["errored"]) == (2, 0, 0)
    (vout,) = report["measurements"]
    assert vout["worst_case"]["corner_id"] == _FIRST
    assert vout["min"] == {"corner_id": _FIRST, "value": pytest.approx(0.77)}
    assert vout["max"] == {"corner_id": _SECOND, "value": pytest.approx(1.115)}
    # The report says what ran, and nothing calls it a regrade.
    assert report["environment"]["unit_selection"] == {
        "selected_corner_ids": [_FIRST, _SECOND],
        "expanded_unit_count": 8,
    }
    assert "regrade" not in report["environment"]


def test_params_and_sample_index_survive_the_selection(tmp_path):
    path = _request(
        tmp_path,
        corners={
            "process": ["tt"],
            "temperature_c": [27, 85],
            "params": {"vdd": [1.62, 1.98]},
        },
        body=".param vdd=1.8\nVdd vdd 0 DC {vdd}\nR1 vdd out {1k*corner_scale}\n",
        monte_carlo={"n": 2, "seed": 20260801, "vary": "mismatch"},
        exclude=[{"temperature_c": 27, "params": {"vdd": 1.98}}],
    )
    full = {u["corner_id"]: u for u in _dry_units(path)}
    assert len(full) == 6  # 2 x 2 x 2 samples, less the two excluded samples
    target = "tt/novdd/85C/params:vdd=1.98/mc1"

    preview = sim.run_sim(str(path), dry_run=True, select_corner_ids=[target])

    (unit,) = preview["units"]
    assert unit == full[target]
    assert unit["sample_index"] == 1
    for key in ("rndseed", "process_seed", "mismatch_seed"):
        assert unit[key] == full[target][key]
    assert preview["unit_selection"]["expanded_unit_count"] == 6


# --------------------------------------------------------------------------- #
# Refusals, before any unit runs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("ids", [["no-such-corner"], [_FIRST, "no-such-corner"]])
def test_unknown_id_is_refused_before_dispatch_naming_it(tmp_path, monkeypatch, ids):
    launched: list = []
    _no_engine(monkeypatch, launched)
    path = _request(tmp_path)
    with pytest.raises(SimError, match="no-such-corner") as error:
        sim.run_sim(str(path), select_corner_ids=ids)
    assert "--corner names corner id(s) absent" in str(error.value)
    assert "expands to 8 unit(s)" in str(error.value)
    assert launched == []


def test_excluded_unit_is_not_selectable(tmp_path, monkeypatch):
    launched: list = []
    _no_engine(monkeypatch, launched)
    path = _request(tmp_path, exclude=[{"temperature_c": -40}])
    assert _FIRST not in {u["corner_id"] for u in _dry_units(path)}
    with pytest.raises(SimError, match=_FIRST):
        sim.run_sim(str(path), select_corner_ids=[_FIRST])
    assert launched == []


@pytest.mark.parametrize(
    ("ids", "message"),
    [
        ([_FIRST, _FIRST], "repeats corner id"),
        ([], "selection is empty"),
        ([""], "non-empty string"),
        ("tt", "must be a list of corner ids"),
    ],
)
def test_malformed_selections_are_refused(tmp_path, ids, message):
    with pytest.raises(SimError, match=message):
        sim.run_sim(str(_request(tmp_path)), dry_run=True, select_corner_ids=ids)


@pytest.mark.parametrize("field", ["decks", "commands"])
def test_requests_without_corner_ids_refuse_a_selection(field):
    with pytest.raises(
        SimError, match="deck-list or command-list request carries none"
    ):
        sim_unit_select.apply({field: []}, [_FIRST])


@pytest.mark.parametrize(
    ("flag", "value", "selection"),
    [
        ("--shard", "0/2", sim_slice.UnitSlice(shard=(0, 2))),
        ("--units", "0:1", sim_slice.UnitSlice(units=(0, 1))),
    ],
)
def test_a_slice_cannot_narrow_a_selection(tmp_path, capsys, flag, value, selection):
    """``--shard``/``--units`` slice the whole expansion for a later
    ``sim-merge --slices``; together with ``--corner`` the report would name
    two unit counts, so the pair is refused before launch -- at the CLI and
    for API callers alike."""
    path = _request(tmp_path)
    code = main(["sim", str(path), "--corner", _FIRST, flag, value])
    out = capsys.readouterr()
    assert code == 2
    assert "--corner" in out.err and flag in out.err

    ids = [_FIRST, _SECOND]
    with pytest.raises(SimError, match="--corner cannot be combined with --shard"):
        sim.run_sim(
            str(path), dry_run=True, select_corner_ids=ids, unit_slice=selection
        )

    # A staged request already carries the selection without a CLI flag.
    staged = _request(tmp_path, _regrade={"select_corner_ids": ids})
    with pytest.raises(SimError, match="--corner cannot be combined with --shard"):
        sim.run_sim(str(staged), dry_run=True, unit_slice=selection)


def test_a_selection_keeps_the_request_identity(tmp_path, monkeypatch):
    """A selection is a subset of the grid, not another request: the recorded
    ``request_identity`` is the unrestricted sweep's."""
    _stub_engine(monkeypatch)
    path = _request(tmp_path)
    full = sim.run_sim(str(path), backend="local", artifacts_dir=str(tmp_path / "full"))
    selected = sim.run_sim(
        str(path),
        backend="local",
        artifacts_dir=str(tmp_path / "probe"),
        select_corner_ids=[_FIRST],
    )
    assert (
        selected["environment"]["request_identity"]
        == full["environment"]["request_identity"]
    )


@pytest.mark.parametrize(
    "settings", [{"tmax": "1p"}, {"ngspice_options": {"reltol": 1e-4}}]
)
def test_tightening_settings_changes_request_identity(settings):
    request = {"netlist": "body.spice"}
    selection = {"select_corner_ids": ["a"]}
    plain = {**request, "_regrade": selection}
    tightened = {**request, "_regrade": {**selection, **settings}}
    assert request_identity(plain) == request_identity(request)
    assert request_identity(tightened) != request_identity(request)


def test_a_request_selection_is_never_overwritten():
    request = {"_regrade": {"select_corner_ids": ["a"], "tmax": "25p"}}
    with pytest.raises(SimError, match="cannot be combined with a request"):
        sim_unit_select.apply(request, ["b"])
    assert sim_unit_select.apply(request, None) is request


# --------------------------------------------------------------------------- #
# The CLI
# --------------------------------------------------------------------------- #


def test_cli_dry_run_text_and_json_show_n_of_m(tmp_path, capsys):
    path = _request(tmp_path)
    code = main(
        [
            "sim",
            str(path),
            "--backend",
            "local",
            "--corner",
            _FIRST,
            "--corner",
            _SECOND,
            "--dry-run",
        ]
    )
    text = capsys.readouterr().out
    assert code == 0
    assert "klt sim --dry-run: valid (2 unit(s), engine=ngspice, backend=local)" in text
    assert f"selected: 2 of 8 unit(s) by --corner: {_FIRST}, {_SECOND}" in text
    assert [_FIRST, _SECOND] == re.findall(r"^  (\S+/\S+/\S+C)$", text, re.M)

    code = main(
        [
            "sim",
            str(path),
            "--backend",
            "local",
            "--corner",
            _FIRST,
            "--corner",
            _SECOND,
            "--dry-run",
            "--format",
            "json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["unit_selection"]["expanded_unit_count"] == 8
    assert [u["corner_id"] for u in report["units"]] == [_FIRST, _SECOND]


def test_cli_sweep_text_identifies_the_partial_coverage(tmp_path, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    path = _request(tmp_path)
    code = main(
        [
            "sim",
            str(path),
            "--backend",
            "local",
            "--corner",
            _FIRST,
            "--corner",
            _SECOND,
            "-o",
            str(tmp_path / "probe"),
        ]
    )
    text = capsys.readouterr().out
    assert code == 0
    assert "corners: 2  passed: 2  failed: 0  errored: 0  inconclusive: 0" in text
    assert f"selected: 2 of 8 unit(s) by --corner: {_FIRST}, {_SECOND}" in text
    # An unrestricted sweep carries no selection line.
    code = main(["sim", str(path), "--backend", "local", "-o", str(tmp_path / "full")])
    assert code == 0 and "selected:" not in capsys.readouterr().out


def test_cli_unknown_id_exits_nonzero_naming_the_id(tmp_path, capsys):
    path = _request(tmp_path)
    code = main(
        [
            "sim",
            str(path),
            "--backend",
            "local",
            "--corner",
            "no-such-corner",
            "--corner",
            _FIRST,
            "--format",
            "json",
        ]
    )
    out = capsys.readouterr()
    assert code == 1
    assert "no-such-corner" in out.err + out.out
    assert json.loads(out.err)["error"]["command"] == "sim"


@pytest.mark.parametrize(
    "mode",
    [
        ["--batch-set", "request.json"],
        ["--op-lint"],
        ["--job-status", "job-1"],
        ["--job-status", ""],
        ["--cancel", "job-1"],
        ["--cancel", ""],
        ["--list-jobs"],
        ["--find-completed"],
        ["--check", "report.json"],
        ["--check-models", "body.spice"],
        ["--check-models", ""],
    ],
)
def test_cli_refuses_corner_in_a_mode_that_cannot_select(tmp_path, capsys, mode):
    path = _request(tmp_path)
    # `--op-lint` and `--find-completed` read the request; the others take none.
    with_request = mode[0] in {"--op-lint", "--find-completed"}
    argv = ["sim", *([str(path)] if with_request else []), "--corner", _FIRST, *mode]
    code = main(argv)
    out = capsys.readouterr()
    assert code == 2
    assert "--corner" in out.err + out.out


# --------------------------------------------------------------------------- #
# Regrade and compare-decks are unchanged
# --------------------------------------------------------------------------- #


def test_a_regrade_document_still_reports_environment_regrade():
    tightened = {"select_corner_ids": ["a"], "tmax": "25p", "ngspice_options": {}}
    assert sim_regrade.is_unit_selection(tightened) is False
    assert sim_regrade.is_unit_selection({"select_corner_ids": ["a"]}) is True
    assert sim_regrade.is_unit_selection({}) is False
    assert sim_regrade.is_unit_selection(None) is False
    analysis = {"kind": "tran", "args": "1n 1u"}
    entries = sim_regrade.regrade_environment_entries(
        {"_regrade": tightened}, analysis, "ngspice"
    )
    assert entries["regrade"]["tmax"] == "25p"
    assert sim_unit_select.report_entry({"_regrade": tightened}, [], 3) == {}
    missing = sim_regrade._absent_ids_error(False, ["a"], 3)
    assert "regrade selection names corner id(s) absent" in str(missing)

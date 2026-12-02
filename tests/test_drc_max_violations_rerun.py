"""``--check --rerun`` replays a capped report's ``--max-violations`` cap
(issue #8226).

A report whose ``violations[]`` was truncated by ``--max-violations N`` used
to be unverifiable under ``klt drc --check <report> --rerun``: the replay ran
uncapped, so an unchanged layout and deck always drifted on ``violations``,
``violations_truncated`` and ``violations_serialized`` (exit 3). Both engines
already record the cap whenever it bites -- ``violations_truncated: true``
with ``violations_serialized == N`` -- so ``rerun_drc_report`` now replays
that count through ``shared_rerun_kwargs`` (with the recorded ``top`` and
negative control) on both engine branches. ``--max-violations`` alongside
``--check`` is now a clean exit-1 error, like ``--rules``/``--waivers``/
``--tile``.

The native engine is exercised through a stubbed KLayout subprocess that
derives one marker per drawn poly bar from the input GDS, so editing the
layout changes the fresh report the way a real deck would. Kept in its own
module so ``tests/test_drc.py`` stays under its per-file size ceiling.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.drc_klayout_engine as engine_module
from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from klayout_tools.drc import DrcError, rerun_drc_report, run_drc
from klayout_tools.drc_klayout_engine import run_drc_klayout_engine
from klayout_tools.drc_rerun_replay import shared_rerun_kwargs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

ENGINES = ("curated", "klayout")

#: Three seeded `poly.width.1` bars, far enough apart that only width fires.
_THREE_BARS = (0, 5000, 10000)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so the layouts resolve repo-scoped and
    ``--check``/``--rerun`` can locate them (issue #2659, as in
    ``tests/test_drc.py``)."""

    (tmp_path / ".git").mkdir()
    return tmp_path


def _write_bars(path: Path, xs, *, top: str = "TOP") -> str:
    """A layout whose top cell carries one 50-dbu-wide (< 150 dbu) poly bar
    at each ``x`` -- one seeded ``poly.width.1`` violation per bar."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    poly = layout.layer(66, 20)
    layout.set_info(poly, kdb.LayerInfo(66, 20, "poly.drawing"))
    cell = layout.create_cell(top)
    for x in xs:
        cell.shapes(poly).insert(kdb.Box(x, 0, x + 50, 2000))
    if not xs:
        cell.shapes(poly).insert(kdb.Box(0, 0, 200, 2000))  # clean, non-empty
    layout.write(str(path))
    return str(path)


def _rdb_for(gds: str) -> str:
    """A KLayout RDB with one ``W.1`` polygon marker per narrow poly bar in
    the input's top cell -- what a width deck would report on it."""
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.top_cell()
    items = []
    for shape in top.shapes(layout.layer(66, 20)).each():
        box = shape.bbox()
        if box.width() >= 150:
            continue
        x0, y0, x1, y1 = (
            v * layout.dbu for v in (box.left, box.bottom, box.right, box.top)
        )
        items.append(
            "  <item><category>'W.1'</category>"
            f"<cell>{top.name}</cell><values>"
            f"<value>polygon: ({x0},{y0};{x0},{y1};{x1},{y1};{x1},{y0})</value>"
            "</values></item>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<report-database>\n'
        " <description>stub</description>\n <categories>\n"
        "  <category><name>W.1</name><description>width</description></category>\n"
        "  <category><name>S.1</name><description>space</description></category>\n"
        f" </categories>\n <cells>\n  <cell><name>{top.name}</name></cell>\n"
        " </cells>\n <items>\n" + "\n".join(items) + "\n </items>\n</report-database>\n"
    )


@pytest.fixture
def stub_klayout(monkeypatch):
    """Stub the native engine's KLayout launch with :func:`_rdb_for`; any
    other subprocess (a build-identity or PDK probe) runs for real."""
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[1:] == ["-v"]:
            return fake_completed(stdout="KLayout 0.30.12\n")
        report = next((a for a in cmd if a.startswith("report=")), None)
        if report is None:
            return real_run(cmd, *args, **kwargs)
        gds = next(a for a in cmd if a.startswith("input=")).split("=", 1)[1]
        Path(report.split("=", 1)[1]).write_text(_rdb_for(gds), encoding="utf-8")
        return fake_completed()

    monkeypatch.setattr(engine_module.subprocess, "run", fake_run)


def _record(tmp_path: Path, engine: str, gds: str, **kwargs) -> str:
    """Run ``engine`` on ``gds`` and commit the report to disk."""
    if engine == "curated":
        report = run_drc(gds, "sky130", **kwargs)
    else:
        deck = tmp_path / "deck.lydrc"
        deck.write_text("# stub deck\n", encoding="utf-8")
        report = run_drc_klayout_engine(gds, str(deck), **kwargs)
    path = tmp_path / f"{engine}.drc.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


def _rerun_cli(report: str, capsys) -> tuple[int, dict]:
    capsys.readouterr()
    code = main(["drc", "--check", report, "--rerun", "--format", "json"])
    out = capsys.readouterr()
    return code, json.loads(out.out or out.err)


def _drift_fields(result: dict) -> set[str]:
    return {entry["field"] for entry in result["drift"]}


# ---------------------------------------------------------------------------
# unchanged layout: every cap replays to `match`
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("cap", [0, 1])
def test_truncated_report_reruns_as_match(tmp_path, capsys, engine, cap):
    gds = _write_bars(tmp_path / "bars.gds", _THREE_BARS)
    report = _record(tmp_path, engine, gds, max_violations=cap)
    committed = json.loads(Path(report).read_text())
    assert committed["violations_truncated"] is True
    assert committed["violations_serialized"] == cap
    assert committed["violation_count"] == 3

    code, result = _rerun_cli(report, capsys)

    assert (code, result["status"], result["drift"]) == (0, "match", [])
    assert result["fresh"]["violations_serialized"] == cap
    assert len(result["fresh"]["violations"]) == cap


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("cap", [None, 3, 10])
def test_untruncated_report_reruns_uncapped_as_match(tmp_path, engine, cap):
    """No cap, or a cap at/above the count: the report carries no truncation
    pair, so the replay stays uncapped and still matches."""
    gds = _write_bars(tmp_path / "bars.gds", _THREE_BARS)
    report = _record(tmp_path, engine, gds, max_violations=cap)
    committed = json.loads(Path(report).read_text())
    assert "violations_truncated" not in committed
    assert shared_rerun_kwargs(committed)["max_violations"] is None

    result = rerun_drc_report(report)

    assert result["status"] == "match"
    assert len(result["fresh"]["violations"]) == 3


# ---------------------------------------------------------------------------
# real drift on a capped report is not masked
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
def test_added_marker_past_the_cap_drifts(tmp_path, capsys, engine):
    """A fourth marker after the stored one leaves the serialized marker
    identical; the true totals still drift."""
    path = tmp_path / "bars.gds"
    report = _record(tmp_path, engine, _write_bars(path, _THREE_BARS), max_violations=1)
    _write_bars(path, (*_THREE_BARS, 15000))

    committed = json.loads(Path(report).read_text())

    code, result = _rerun_cli(report, capsys)

    assert (code, result["status"]) == (3, "drifted")
    assert result["fresh"]["violations"] == committed["violations"]
    fields = _drift_fields(result)
    assert "violation_count" in fields
    assert any(f.startswith("rule_counts") for f in fields)


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
def test_count_falling_to_the_cap_drifts(tmp_path, capsys, engine):
    """Dropping to `<= N` clears the fresh report's truncation pair."""
    path = tmp_path / "bars.gds"
    report = _record(tmp_path, engine, _write_bars(path, _THREE_BARS), max_violations=1)
    _write_bars(path, _THREE_BARS[:1])

    code, result = _rerun_cli(report, capsys)

    assert (code, result["status"]) == (3, "drifted")
    assert result["fresh"]["violation_count"] == 1
    assert "violations_truncated" not in result["fresh"]
    assert "violation_count" in _drift_fields(result)


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
def test_moved_serialized_marker_drifts(tmp_path, capsys, engine):
    """Same total, but the one serialized marker moved."""
    path = tmp_path / "bars.gds"
    report = _record(tmp_path, engine, _write_bars(path, _THREE_BARS), max_violations=1)
    _write_bars(path, (1000, *_THREE_BARS[1:]))

    code, result = _rerun_cli(report, capsys)

    assert (code, result["status"]) == (3, "drifted")
    assert result["fresh"]["violation_count"] == 3
    fields = _drift_fields(result)
    assert "violation_count" not in fields
    assert any(f.startswith("violations.0.") for f in fields)


# ---------------------------------------------------------------------------
# malformed truncation pair: exit-1 error, never an uncapped replay
# ---------------------------------------------------------------------------

_MALFORMED_PAIRS = [
    {"violations_truncated": False, "violations_serialized": 1},
    {"violations_truncated": False},
    {"violations_truncated": 1, "violations_serialized": 1},
    {"violations_truncated": "true", "violations_serialized": 1},
    {"violations_serialized": 1},
    {"violations_truncated": True},
    {"violations_truncated": True, "violations_serialized": True},
    {"violations_truncated": True, "violations_serialized": "1"},
    {"violations_truncated": True, "violations_serialized": 1.0},
    {"violations_truncated": True, "violations_serialized": -1},
]


@pytest.mark.parametrize("pair", _MALFORMED_PAIRS)
def test_malformed_pair_raises_drc_error(pair):
    with pytest.raises(DrcError) as exc:
        shared_rerun_kwargs(pair)
    assert "violations_" in str(exc.value)


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("pair", _MALFORMED_PAIRS)
def test_malformed_pair_reruns_as_exit_one(tmp_path, capsys, engine, pair):
    gds = _write_bars(tmp_path / "bars.gds", _THREE_BARS)
    report = _record(tmp_path, engine, gds, max_violations=1)
    committed = json.loads(Path(report).read_text())
    del committed["violations_truncated"], committed["violations_serialized"]
    committed.update(pair)
    Path(report).write_text(json.dumps(committed), encoding="utf-8")

    code, result = _rerun_cli(report, capsys)

    assert code == 1
    assert "violations_" in result["error"]["message"]


# ---------------------------------------------------------------------------
# cap + negative control replay together, and neither masks the other
# ---------------------------------------------------------------------------


def _record_controlled(tmp_path, engine, cap):
    primary = _write_bars(tmp_path / "primary.gds", (0, 5000))
    control = _write_bars(tmp_path / "control.gds", (0,), top="CONTROL")
    category = "poly.width.1" if engine == "curated" else "W.1"
    report = _record(
        tmp_path,
        engine,
        primary,
        top="TOP",
        max_violations=cap,
        negative_control=control,
        negative_control_categories=[category],
    )
    return primary, control, report


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("cap", [None, 0, 1, 2, 3])
def test_capped_report_with_negative_control_reruns_as_match(
    tmp_path, capsys, engine, cap
):
    _, _, report = _record_controlled(tmp_path, engine, cap)

    code, result = _rerun_cli(report, capsys)

    assert (code, result["status"]) == (0, "match")
    assert result["fresh"]["negative_control"]["status"] == "passed"


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
def test_repaired_primary_still_drifts_under_cap_and_control(tmp_path, capsys, engine):
    primary, _, report = _record_controlled(tmp_path, engine, 1)
    _write_bars(Path(primary), ())

    code, result = _rerun_cli(report, capsys)

    assert (code, result["status"]) == (3, "drifted")
    assert "violation_count" in _drift_fields(result)


@pytest.mark.usefixtures("stub_klayout")
@pytest.mark.parametrize("engine", ENGINES)
def test_repaired_control_still_fails_under_cap(tmp_path, capsys, engine):
    _, control, report = _record_controlled(tmp_path, engine, 1)
    _write_bars(Path(control), (), top="CONTROL")

    code, result = _rerun_cli(report, capsys)

    assert code == 1
    assert result["error"]["code"] == "negative_control_failed"


# ---------------------------------------------------------------------------
# `--max-violations` with `--check` is refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cap", ["0", "1"])
@pytest.mark.parametrize("rerun", [[], ["--rerun"]])
@pytest.mark.parametrize("fmt", ["json", "text"])
def test_check_rejects_max_violations(tmp_path, capsys, cap, rerun, fmt):
    gds = _write_bars(tmp_path / "bars.gds", _THREE_BARS)
    report = _record(tmp_path, "curated", gds)
    capsys.readouterr()

    code = main(
        ["drc", "--check", report, *rerun, "--max-violations", cap, "--format", fmt]
    )

    assert code == 1
    err = capsys.readouterr().err
    assert (
        "--max-violations cannot be combined with --check: --check --rerun "
        "replays the committed report's own recorded violation cap"
    ) in err

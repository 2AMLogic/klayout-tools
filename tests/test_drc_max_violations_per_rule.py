"""``--max-violations-per-rule`` (issue #12294), on both single engines.

``--max-violations N`` keeps the first N markers of a list sorted by rule id,
so one rule that sorts early can take the whole cap and leave every other
failing rule counted but with no location. The per-rule cap keeps the first N
of *each* rule; like the global cap it changes what is serialized and never
what is counted.

The native engine is exercised through a stubbed KLayout subprocess that
derives one marker per drawn narrow bar from the input GDS, as in
``test_drc_max_violations_rerun.py``.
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
from klayout_tools.drc import DrcError, drc_exit_code, run_drc
from klayout_tools.drc_klayout_engine import run_drc_klayout_engine
from klayout_tools.drc_rerun_replay import shared_rerun_kwargs
from test_drc import _drc_response_validator, _waiver, _waivers_file

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

ENGINES = ("curated", "klayout")

#: (earlier-sorting rule, later-sorting rule) per engine.
RULES = {"curated": ("met1.width.1", "poly.width.1"), "klayout": ("M1.W", "POLY.W")}

_MET1 = (68, 20)
_POLY = (66, 20)
#: Ten met1 bars and one poly bar, far enough apart that only width fires.
_MET1_XS = tuple(range(0, 50_000, 5000))
_POLY_XS = (60_000,)

_CAP_FIELDS = (
    "violations",
    "violations_truncated",
    "violations_serialized",
    "max_violations_per_rule",
)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so the layouts resolve repo-scoped and
    ``--check``/``--rerun`` can locate them (issue #2659)."""

    (tmp_path / ".git").mkdir()
    return tmp_path


def _write_bars(path: Path, met1=_MET1_XS, poly=_POLY_XS) -> str:
    """One 50-dbu-wide (below both width minima) bar at each ``x``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("TOP")
    for layer, xs in ((_MET1, met1), (_POLY, poly)):
        index = layout.layer(*layer)
        for x in xs:
            cell.shapes(index).insert(kdb.Box(x, 0, x + 50, 2000))
    layout.write(str(path))
    return str(path)


def _rdb_for(gds: str) -> str:
    """A KLayout RDB with one polygon marker per narrow bar, in two rule
    categories -- what a width deck would report on the input."""
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.top_cell()
    categories = "".join(
        f"<category><name>{name}</name><description>width</description></category>"
        for name in RULES["klayout"]
    )
    items = []
    for name, layer in zip(RULES["klayout"], (_MET1, _POLY), strict=True):
        for shape in top.shapes(layout.layer(*layer)).each():
            box = shape.bbox()
            x0, y0, x1, y1 = (
                v * layout.dbu for v in (box.left, box.bottom, box.right, box.top)
            )
            items.append(
                f"<item><category>'{name}'</category><cell>{top.name}</cell>"
                f"<values><value>polygon: ({x0},{y0};{x0},{y1};{x1},{y1};{x1},{y0})"
                "</value></values></item>"
            )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<report-database>'
        f"<description>stub</description><categories>{categories}</categories>"
        f"<cells><cell><name>{top.name}</name></cell></cells>"
        f"<items>{''.join(items)}</items></report-database>\n"
    )


@pytest.fixture(autouse=True)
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


def _deck(tmp_path: Path) -> str:
    deck = tmp_path / "deck.lydrc"
    deck.write_text("# stub deck\n", encoding="utf-8")
    return str(deck)


def _run(engine: str, tmp_path: Path, gds: str, **kwargs) -> dict:
    if engine == "curated":
        return run_drc(gds, "sky130", rules=list(RULES["curated"]), **kwargs)
    return run_drc_klayout_engine(gds, _deck(tmp_path), **kwargs)


def _argv(engine: str, tmp_path: Path, gds: str) -> list[str]:
    if engine == "curated":
        rules = ",".join(RULES["curated"])
        return ["drc", gds, "--deck", "sky130", "--rules", rules]
    return ["drc", gds, "--engine", "klayout", "--deck-file", _deck(tmp_path)]


def _request(engine: str, tmp_path: Path, gds: str) -> dict:
    if engine == "curated":
        return {"file": gds, "deck": "sky130", "rules": list(RULES["curated"])}
    return {"file": gds, "engine": "klayout", "deck_file": _deck(tmp_path)}


def _cli(argv: list[str], capsys) -> tuple[int, dict]:
    capsys.readouterr()
    code = main([*argv, "--format", "json"])
    out = capsys.readouterr()
    return code, json.loads(out.out or out.err)


def _without_cap_fields(report: dict) -> dict:
    return {k: v for k, v in report.items() if k not in _CAP_FIELDS}


# ---------------------------------------------------------------------------
# what is serialized, and what is counted
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ENGINES)
def test_each_rule_keeps_its_first_markers(tmp_path, capsys, engine):
    gds = _write_bars(tmp_path / "bars.gds")
    first, second = RULES[engine]

    full = _run(engine, tmp_path, gds)
    capped = _run(engine, tmp_path, gds, max_violations_per_rule=2)

    assert [v["rule"] for v in full["violations"]] == [first] * 10 + [second]
    # The first two of the dominant rule and the one of the other, unaltered
    # (bbox, polygon and attribution included) and in uncapped report order.
    assert capped["violations"] == full["violations"][:2] + full["violations"][10:]
    assert [v["bbox"]["left"] for v in capped["violations"]] == [0, 5000, 60_000]
    assert capped["rule_counts"] == {first: 10, second: 1}
    assert capped["violation_count"] == 11
    assert capped["status"] == full["status"] == "violations"
    assert capped["coverage"] == full["coverage"]
    assert drc_exit_code(capped) == 3
    assert capped["violations_truncated"] is True
    assert capped["violations_serialized"] == len(capped["violations"]) == 3
    assert capped["max_violations_per_rule"] == 2
    assert _without_cap_fields(capped) == _without_cap_fields(full)
    if engine == "curated":
        assert capped["metrics"] == {"drc__error__count": 11}

    argv = [*_argv(engine, tmp_path, gds), "--max-violations-per-rule", "2"]
    code, out = _cli(argv, capsys)
    assert code == 3
    assert out["violations"] == capped["violations"]
    assert out["max_violations_per_rule"] == 2


@pytest.mark.parametrize("engine", ENGINES)
def test_zero_is_summary_only(tmp_path, capsys, engine):
    gds = _write_bars(tmp_path / "bars.gds")
    argv = [*_argv(engine, tmp_path, gds), "--max-violations-per-rule", "0"]

    code, report = _cli(argv, capsys)

    assert code == 3
    assert report["status"] == "violations"
    assert report["violations"] == []
    assert report["violation_count"] == 11
    assert sorted(report["rule_counts"].values()) == [1, 10]
    assert report["violations_truncated"] is True
    assert report["violations_serialized"] == 0
    assert report["max_violations_per_rule"] == 0


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("cap", [10, 11])
def test_cap_no_rule_exceeds_is_byte_identical(tmp_path, engine, cap):
    """Eleven markers overall exceed N = 10, but no single rule does."""
    gds = _write_bars(tmp_path / "bars.gds")

    full = _run(engine, tmp_path, gds)
    report = _run(engine, tmp_path, gds, max_violations_per_rule=cap)

    assert json.dumps(report) == json.dumps(full)


def test_waived_marker_does_not_use_the_quota(tmp_path):
    """The two waived markers sort ahead of the two kept ones, so a cap taken
    before waivers would serialize neither kept marker."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    poly = layout.layer(*_POLY)
    top = layout.create_cell("TOP")
    x = 0
    for name in ("sky130_fd_sc_hd__inv_2", "sky130_fd_sc_hd__nand2_1"):
        cell = layout.create_cell(name)
        cell.shapes(poly).insert(kdb.Box(0, 0, 50, 2000))
        for _ in range(2):
            top.insert(
                kdb.CellInstArray(cell.cell_index(), kdb.Trans(kdb.Vector(x, 0)))
            )
            x += 5000
    gds = str(tmp_path / "waived.gds")
    layout.write(gds)
    waivers = _waivers_file(tmp_path, [_waiver()])

    full = run_drc(gds, "sky130", waivers_file=waivers)
    capped = run_drc(gds, "sky130", waivers_file=waivers, max_violations_per_rule=1)

    assert capped["violations"] == full["violations"][:1]
    assert capped["violations"][0]["bbox"]["left"] == 10_000
    assert capped["violation_count"] == 2
    assert capped["violations_serialized"] == 1
    assert capped["waived_count"] == 2
    assert capped["waived"] == full["waived"]
    assert _without_cap_fields(capped) == _without_cap_fields(full)
    _drc_response_validator().validate(capped)


# ---------------------------------------------------------------------------
# request document and input errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ENGINES)
def test_request_document_matches_argv(tmp_path, capsys, engine):
    gds = _write_bars(tmp_path / "bars.gds")
    request = tmp_path / "req.json"
    body = _request(engine, tmp_path, gds)
    request.write_text(json.dumps({**body, "max_violations_per_rule": 2}))

    from_argv = _cli(
        [*_argv(engine, tmp_path, gds), "--max-violations-per-rule", "2"], capsys
    )
    from_request = _cli(["drc", str(request)], capsys)

    assert from_request == from_argv
    assert from_request[0] == 3
    assert from_request[1]["violations_serialized"] == 3


_BAD_CAPS = [
    ({"max_violations_per_rule": -1}, "--max-violations-per-rule must be >= 0"),
    (
        {"max_violations_per_rule": 1, "max_violations": 1},
        "--max-violations and --max-violations-per-rule cannot be combined",
    ),
]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("caps, message", _BAD_CAPS)
def test_bad_caps_are_input_errors(tmp_path, capsys, engine, caps, message):
    gds = _write_bars(tmp_path / "bars.gds")
    request = tmp_path / "req.json"
    request.write_text(json.dumps({**_request(engine, tmp_path, gds), **caps}))
    flags = [
        arg
        for key, value in caps.items()
        for arg in (f"--{key.replace('_', '-')}", str(value))
    ]

    for argv in ([*_argv(engine, tmp_path, gds), *flags], ["drc", str(request)]):
        code, out = _cli(argv, capsys)
        assert code == 1
        assert message in out["error"]["message"]

    # The library refuses the same, before it reads the layout.
    with pytest.raises(DrcError, match=message):
        _run(engine, tmp_path, str(tmp_path / "absent.gds"), **caps)


@pytest.mark.parametrize("value", [True, 1.5, "2", [2]])
def test_request_field_must_be_an_integer(tmp_path, capsys, value):
    gds = _write_bars(tmp_path / "bars.gds")
    request = tmp_path / "req.json"
    body = _request("curated", tmp_path, gds)
    request.write_text(json.dumps({**body, "max_violations_per_rule": value}))

    code, out = _cli(["drc", str(request)], capsys)

    assert code == 1
    assert "max_violations_per_rule" in out["error"]["message"]


@pytest.mark.parametrize("as_request", [False, True])
def test_engine_both_rejects_per_rule_cap(tmp_path, capsys, as_request):
    gds = _write_bars(tmp_path / "bars.gds")
    body = {"file": gds, "deck": "sky130", "engine": "both"}
    argv = ["drc", gds, "--deck", "sky130", "--engine", "both"]
    argv += ["--max-violations-per-rule", "1"]
    if as_request:
        request = tmp_path / "req.json"
        request.write_text(json.dumps({**body, "max_violations_per_rule": 1}))
        argv = ["drc", str(request)]

    code, out = _cli(argv, capsys)

    assert code == 1
    assert (
        "--max-violations-per-rule is not supported with --engine both"
        in (out["error"]["message"])
    )


@pytest.mark.parametrize("rerun", [[], ["--rerun"]])
def test_check_rejects_per_rule_cap(capsys, rerun):
    argv = ["drc", "--check", "report.json", *rerun, "--max-violations-per-rule", "1"]

    code, out = _cli(argv, capsys)

    assert code == 1
    assert (
        "--max-violations-per-rule cannot be combined with --check"
        in (out["error"]["message"])
    )


# ---------------------------------------------------------------------------
# schema and --check --rerun
# ---------------------------------------------------------------------------


def _record(tmp_path: Path, report: dict) -> str:
    path = tmp_path / "capped.drc.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("cap, serialized", [(0, 0), (1, 2), (2, 3)])
def test_capped_report_validates_and_reruns_as_match(
    tmp_path, capsys, engine, cap, serialized
):
    gds = _write_bars(tmp_path / "bars.gds")
    report = _run(engine, tmp_path, gds, max_violations_per_rule=cap)
    assert report["violations_serialized"] == serialized
    _drc_response_validator().validate(report)

    code, result = _cli(
        ["drc", "--check", _record(tmp_path, report), "--rerun"], capsys
    )

    assert (code, result["status"], result["drift"]) == (0, "match", [])
    assert result["fresh"]["max_violations_per_rule"] == cap
    assert len(result["fresh"]["violations"]) == serialized


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    "edit",
    [
        {"met1": (*_MET1_XS, 70_000)},  # a marker past the cap
        {"poly": (61_000,)},  # a serialized marker moved
    ],
)
def test_capped_report_still_drifts(tmp_path, capsys, engine, edit):
    path = tmp_path / "bars.gds"
    report = _run(engine, tmp_path, _write_bars(path), max_violations_per_rule=1)
    recorded = _record(tmp_path, report)
    _write_bars(path, **edit)

    code, result = _cli(["drc", "--check", recorded, "--rerun"], capsys)

    assert (code, result["status"]) == (3, "drifted")


_PAIR = {"violations_truncated": True, "violations_serialized": 3}


@pytest.mark.parametrize(
    "fields",
    [
        {"max_violations_per_rule": 2},
        {"violations_truncated": True, "max_violations_per_rule": 2},
        {"violations_serialized": 3, "max_violations_per_rule": 2},
        *({**_PAIR, "max_violations_per_rule": bad} for bad in (-1, True, "2", None)),
    ],
)
def test_malformed_recorded_cap_raises(fields):
    with pytest.raises(DrcError, match="violation"):
        shared_rerun_kwargs(fields)


def test_recorded_cap_replays_as_the_matching_argument():
    per_rule = shared_rerun_kwargs({**_PAIR, "max_violations_per_rule": 2})
    overall = shared_rerun_kwargs(_PAIR)

    assert (per_rule["max_violations"], per_rule["max_violations_per_rule"]) == (
        None,
        2,
    )
    assert (overall["max_violations"], overall["max_violations_per_rule"]) == (3, None)


def test_schema_requires_truncation_fields_with_per_rule_cap(tmp_path):
    validator = _drc_response_validator()
    report = run_drc(_write_bars(tmp_path / "bars.gds"), "sky130")

    assert not validator.is_valid({**report, "max_violations_per_rule": 1})

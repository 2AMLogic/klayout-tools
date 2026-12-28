"""Test native DRC constant overrides through stubbed and installed sky130A decks."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.drc_batch as drc_batch
import klayout_tools.drc_klayout_launch as launch_module
from helpers.subprocess_fakes import fake_completed
from klayout_tools import pdk
from klayout_tools.cli import main
from test_drc_klayout_engine import _EDGE_PAIR_RDB
from test_drc_sky130a_feol_sibling_deck import _install

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CATEGORIES_RDB = """<?xml version="1.0" encoding="utf-8"?>
<report-database>
 <description>stub</description>
 <categories>
  <category>
   <name>hvi.2</name>
   <description>min. hvi spacing</description>
  </category>
 </categories>
 <cells>
  <cell><name>TOP</name></cell>
 </cells>
 <items>
 </items>
</report-database>
"""


@pytest.fixture(autouse=True)
def _no_ambient_pdk(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)


class _Launch:
    """What the stub was asked to run: the deck path and its bytes."""

    def __init__(self, cmd: list[str]):
        self.deck = cmd[cmd.index("-r") + 1]
        self.deck_bytes = Path(self.deck).read_bytes()
        self.input = next(a for a in cmd if a.startswith("input=")).split("=", 1)[1]


def _stub_klayout(monkeypatch, launches: list[_Launch], control_rdb: str | None = None):
    """Stand in for ``klayout -b -r <deck>``: record each launch (reading the
    derived deck before the scratch directory goes) and write a finding-free
    report declaring ``hvi.2``, or ``control_rdb`` for the control layout."""

    def fake_run(cmd, capture_output, text, timeout, *, errors=None):
        if not any(a.startswith("report=") for a in cmd):
            return fake_completed(stdout="KLayout 0.30.12\n")  # the `-v` probe
        launch = _Launch(cmd)
        launches.append(launch)
        report_arg = next(a for a in cmd if a.startswith("report="))
        rdb = control_rdb if Path(launch.input).name == "bad.gds" else _CATEGORIES_RDB
        Path(report_arg.split("=", 1)[1]).write_text(rdb, encoding="utf-8")
        return fake_completed()

    monkeypatch.setattr(launch_module.subprocess, "run", fake_run)


def _default_deck(root: str) -> str:
    return str(
        Path(root) / "sky130A" / "libs.tech" / "klayout" / "drc" / "sky130A.lydrc"
    )


def _sha256(path: str) -> str:
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_gds(path: Path, layer=(75, 20)) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(*layer)).insert(kdb.Box(0, 0, 1000, 1000))
    layout.write(str(path))
    return str(path)


def _run_args(gds: str, root: str, *extra: str, engine: str = "klayout") -> list[str]:
    return [
        "drc",
        gds,
        "--engine",
        engine,
        "--pdk",
        "sky130A",
        "--pdk-root",
        root,
        "--top",
        "TOP",
        "--format",
        "json",
        *extra,
    ]


def _error(capsys) -> str:
    return json.loads(capsys.readouterr().err)["error"]["message"]


@pytest.fixture
def two_branch_deck(tmp_path: Path) -> str:
    """``sky130A_mr.drc``'s shape: the switch is set in both branches."""
    deck = tmp_path / "sky130A_mr.drc"
    deck.write_text(
        'if $feol == "0" || $feol == "false"\n'
        "    FEOL = false\n"
        "else\n"
        "    FEOL = true\n"
        "end\n",
        encoding="utf-8",
    )
    return str(deck)


# --------------------------------------------------------------------------- #
# Stubbed: the launch and its provenance
# --------------------------------------------------------------------------- #


def test_define_launches_a_scratch_copy_and_records_it(tmp_path, monkeypatch, capsys):
    """The installed deck is never launched or written; the copy klt derives
    differs from it by the one literal, and ``provenance.deck`` keeps the
    installed deck's hash while recording the launched one and the change."""
    root = _install(tmp_path, "sky130A")
    deck = _default_deck(root)
    source = Path(deck).read_bytes()
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert main(_run_args(gds, root, "--deck-define", "FEOL=true")) == 4

    (launch,) = launches
    assert launch.deck != deck
    assert Path(launch.deck).name == "sky130A.lydrc"
    assert not Path(launch.deck).is_file()  # the scratch directory is gone
    assert launch.deck_bytes == source.replace(b"FEOL    = false", b"FEOL    = true")
    assert Path(deck).read_bytes() == source
    report = json.loads(capsys.readouterr().out)
    assert report["deck"].endswith("sky130A.lydrc")
    assert report["provenance"]["deck"] == {
        "name": "sky130A.lydrc",
        "content_hash": _sha256(deck),
        "released": False,
        "defines": {
            "source_content_hash": _sha256(deck),
            "launched_content_hash": "sha256:"
            + hashlib.sha256(launch.deck_bytes).hexdigest(),
            "changes": [{"name": "FEOL", "from": "false", "to": "true", "line": 1}],
        },
    }
    assert report["coverage"]["rule_categories"] == ["hvi.2"]
    _assert_conforms_to_response_schema(report)


def _assert_conforms_to_response_schema(report: dict) -> None:
    import jsonschema
    from referencing import Registry, Resource

    schemas = Path(__file__).resolve().parents[1] / "docs" / "schemas"
    schema = json.loads((schemas / "drc-response.schema.json").read_text())
    coverage = json.loads((schemas / "coverage.schema.json").read_text())
    jsonschema.Draft202012Validator(
        schema,
        registry=Registry().with_resource(
            coverage["$id"], Resource.from_contents(coverage)
        ),
    ).validate(report)


def test_without_a_define_the_installed_deck_is_launched_as_is(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert main(_run_args(gds, root)) == 4

    (launch,) = launches
    assert launch.deck == _default_deck(root)
    assert "defines" not in json.loads(capsys.readouterr().out)["provenance"]["deck"]


def test_a_define_and_a_deck_var_are_recorded_side_by_side(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert (
        main(_run_args(gds, root, "--deck-define", "FEOL=true", "--deck-var", "thr=2"))
        == 4
    )

    deck = json.loads(capsys.readouterr().out)["provenance"]["deck"]
    assert deck["options"] == {"thr": "2"}
    assert [c["name"] for c in deck["defines"]["changes"]] == ["FEOL"]


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (["--deck-define", "NOPE=true"], "assigns NOPE nowhere"),
        (["--deck-define", "FEOL=1"], "VALUE must be true or false"),
        (["--deck-define", "BEOL"], "is not KEY=VALUE"),
        (
            ["--deck-define", "BEOL=false", "--deck-var", "feol=true"],
            "sky130A_mr.drc assigns BEOL nowhere",
        ),
    ],
)
def test_an_impossible_define_is_refused_before_any_launch(
    tmp_path, monkeypatch, capsys, extra, expected
):
    """The last row: the define is checked against the deck the ``feol``
    opt-in selected (the sibling), not the default deck."""
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert main(_run_args(gds, root, *extra)) == 1

    assert expected in _error(capsys)
    assert launches == []


def test_the_issue_ready_case_is_refused_before_any_launch(
    tmp_path, monkeypatch, capsys, two_branch_deck
):
    """``sky130A_mr.drc``'s shape: ``FEOL`` is set in both branches of an
    ``if``, so there is no one line to rewrite and nothing is launched."""
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert (
        main(
            [
                "drc",
                gds,
                "--engine",
                "klayout",
                "--deck-file",
                two_branch_deck,
                "--deck-define",
                "FEOL=true",
                "--top",
                "TOP",
                "--format",
                "json",
            ]
        )
        == 1
    )

    message = _error(capsys)
    assert (
        "sky130A_mr.drc assigns FEOL as a boolean constant 2 times (lines 2, 4)"
        in message
    )
    assert launches == []


@pytest.mark.parametrize("mode", [[], ["--print-deck-hash"], ["--backend", "batch"]])
def test_the_curated_engine_refuses_a_define_rather_than_dropping_it(
    tmp_path, monkeypatch, capsys, mode
):
    def unexpected_submission(*args, **kwargs):
        pytest.fail("a curated request with --deck-define reached the batch backend")

    monkeypatch.setattr(drc_batch, "run_drc_batch", unexpected_submission)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert (
        main(
            [
                "drc",
                gds,
                "--deck",
                "sky130",
                "--deck-define",
                "FEOL=true",
                "--format",
                "json",
                *mode,
            ]
        )
        == 1
    )
    assert "--deck-define requires --engine klayout or both" in _error(capsys)


def test_a_negative_control_runs_under_the_same_define(tmp_path, monkeypatch, capsys):
    """The control is checked exactly like the layout under test, so it runs
    the derived deck too -- and an impossible define is refused as the
    caller's own error, never attributed to the control."""
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches, control_rdb=_EDGE_PAIR_RDB)
    gds = _write_gds(tmp_path / "hvi.gds")
    bad = _write_gds(tmp_path / "bad.gds", layer=(67, 20))

    assert (
        main(
            _run_args(
                gds, root, "--deck-define", "FEOL=true", "--negative-control", bad
            )
        )
        == 4  # a passing control still leaves an unvouched zero-finding run unknown
    )

    assert len(launches) == 2
    assert {Path(launch.input).name for launch in launches} == {"bad.gds", "hvi.gds"}
    assert all(b"FEOL    = true" in launch.deck_bytes for launch in launches)
    assert json.loads(capsys.readouterr().out)["negative_control"]["status"] == "passed"

    assert (
        main(
            _run_args(
                gds, root, "--deck-define", "NOPE=true", "--negative-control", bad
            )
        )
        == 1
    )
    message = _error(capsys)
    assert "assigns NOPE nowhere" in message and "negative control" not in message


# --------------------------------------------------------------------------- #
# Live: the real binary on the installed sky130A decks (skipped without either)
# --------------------------------------------------------------------------- #


def _live_install() -> str | None:
    """The sky130A install root, or ``None`` when the live tier cannot run."""
    if shutil.which("klayout") is None:
        return None
    try:
        return pdk.find_pdk(variant="sky130A")["root"]
    except pdk.PdkNotFoundError:
        return None


@pytest.fixture
def live_install() -> str:
    root = _live_install()
    if root is None:
        pytest.skip("no klayout binary and/or sky130A install")
    return root


def _planted_hvi2_gds(tmp_path: Path) -> str:
    """Two 2 x 2 um ``hvi`` (75/20) squares 0.3 um apart: below the 0.7 um
    ``hvi.2`` spacing of ``sky130A.lydrc``'s FEOL block, which the curated
    deck does not transcribe and ``sky130A_mr.drc`` does not declare."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    hvi = layout.layer(75, 20)
    top.shapes(hvi).insert(kdb.Box(0, 0, 2000, 2000))
    top.shapes(hvi).insert(kdb.Box(2300, 0, 4300, 2000))
    path = tmp_path / "hvi2.gds"
    layout.write(str(path))
    return str(path)


def test_live_planted_lydrc_only_violation_is_reported_only_through_the_define(
    tmp_path, capsys, live_install
):
    root = live_install
    deck = _default_deck(root)
    before = Path(deck).read_bytes()
    gds = _planted_hvi2_gds(tmp_path)
    exits = {}

    def run(label: str, *extra: str) -> dict:
        exits[label] = main(_run_args(gds, root, *extra))
        return json.loads(capsys.readouterr().out)

    default = run("unset")
    maintained = run("mr", "--deck-var", "feol=true")
    override = run("define", "--deck-define", "FEOL=true")

    assert exits == {"unset": 4, "mr": 3, "define": 3}
    assert "hvi.2" not in default["rule_counts"]
    assert "hvi.2" not in maintained["rule_counts"]
    assert maintained["provenance"]["deck"]["name"] == "sky130A_mr.drc"
    assert override["rule_counts"]["hvi.2"] >= 1
    assert "hvi.2" in override["coverage"]["checked"]
    defines = override["provenance"]["deck"]["defines"]
    assert override["provenance"]["deck"]["name"] == "sky130A.lydrc"
    assert (
        defines["source_content_hash"] == override["provenance"]["deck"]["content_hash"]
    )
    assert defines["launched_content_hash"] != defines["source_content_hash"]
    assert defines["changes"] == [
        {"name": "FEOL", "from": "false", "to": "true", "line": 46}
    ]
    assert Path(deck).read_bytes() == before


def test_live_define_matches_a_hand_edited_copy_of_the_deck(
    tmp_path, capsys, live_install
):
    """The route the issue says was the only one that worked: the derived deck
    finds exactly what a hand-edited copy finds, and its hash is that copy's."""
    root = live_install
    gds = _planted_hvi2_gds(tmp_path)
    copy = tmp_path / "sky130A.lydrc"
    copy.write_bytes(
        Path(_default_deck(root))
        .read_bytes()
        .replace(b"FEOL    = false", b"FEOL    = true")
    )

    override_code = main(_run_args(gds, root, "--deck-define", "FEOL=true"))
    override = json.loads(capsys.readouterr().out)
    copy_code = main(_run_args(gds, root, "--deck-file", str(copy)))
    copied = json.loads(capsys.readouterr().out)

    assert (override_code, copy_code) == (3, 3)
    assert override["rule_counts"] == copied["rule_counts"]
    assert override["violations"] == copied["violations"]
    assert (
        override["provenance"]["deck"]["defines"]["launched_content_hash"]
        == _sha256(str(copy))
        == copied["provenance"]["deck"]["content_hash"]
    )

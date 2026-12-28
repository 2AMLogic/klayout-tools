"""``klt drc --engine klayout --deck-define NAME=VALUE`` through the CLI
(issue #11721): the launch, its provenance, and every mode that must either
honour the override or refuse it -- ``--check --rerun``, ``--check``,
``--list-rule-categories``, ``--engine both``, ``--print-deck-hash`` and the
``--backend batch`` request -- never silently drop it.

The stubbed tier stands in for ``klayout -b -r`` and records what it was
asked to launch; the live tier runs the real binary on the installed sky130A
decks and plants the issue's own violation of a ``sky130A.lydrc``-only rule.
The rewrite itself is ``tests/test_drc_deck_define.py``.
"""

from __future__ import annotations

import argparse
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
from klayout_tools.cli._drc_batch_cmd import to_request
from klayout_tools.drc import DrcError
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


def test_the_curated_engine_refuses_a_define_rather_than_dropping_it(tmp_path, capsys):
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
# Stubbed: --check, the listing, --engine both, --print-deck-hash, batch
# --------------------------------------------------------------------------- #


def test_check_rerun_replays_the_define_from_the_recorded_change(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path / "pdk", "sky130A")
    (tmp_path / ".git").mkdir()
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert main(_run_args(gds, root, "--deck-define", "FEOL=true")) == 4
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")

    assert (
        main(
            [
                "drc",
                "--check",
                str(report_path),
                "--rerun",
                "--pdk-root",
                root,
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    run, rerun = launches
    assert b"FEOL    = true" in rerun.deck_bytes
    assert rerun.deck_bytes == run.deck_bytes


def test_check_rerun_of_a_define_report_whose_deck_now_refuses_is_an_error(
    tmp_path, monkeypatch, capsys
):
    """The installed deck changed so the switch is set twice: the replay is
    refused, never run without the override the committed report had."""
    root = _install(tmp_path / "pdk", "sky130A")
    (tmp_path / ".git").mkdir()
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    assert main(_run_args(gds, root, "--deck-define", "FEOL=true")) == 4
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")
    Path(_default_deck(root)).write_text(
        "if x\n  FEOL = false\nelse\n  FEOL = true\nend\n", encoding="utf-8"
    )
    launches.clear()

    assert (
        main(
            [
                "drc",
                "--check",
                str(report_path),
                "--rerun",
                "--pdk-root",
                root,
                "--format",
                "json",
            ]
        )
        == 1
    )

    assert "assigns FEOL as a boolean constant 2 times" in _error(capsys)
    assert launches == []


def test_check_rejects_a_define_flag_and_still_matches_on_the_installed_hash(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path / "pdk", "sky130A")
    (tmp_path / ".git").mkdir()
    _stub_klayout(monkeypatch, [])
    gds = _write_gds(tmp_path / "hvi.gds")
    assert main(_run_args(gds, root, "--deck-define", "FEOL=true")) == 4
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")

    assert (
        main(
            [
                "drc",
                "--check",
                str(report_path),
                "--deck-define",
                "FEOL=true",
                "--format",
                "json",
            ]
        )
        == 1
    )
    assert "--deck-define cannot be combined with --check" in _error(capsys)

    assert (
        main(
            ["drc", "--check", str(report_path), "--pdk-root", root, "--format", "json"]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def _list_args(root: str, *extra: str) -> list[str]:
    return [
        "drc",
        "--list-rule-categories",
        "--engine",
        "klayout",
        "--pdk",
        "sky130A",
        "--pdk-root",
        root,
        *extra,
    ]


def test_list_rule_categories_honours_the_define(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)

    assert main(_list_args(root, "--deck-define", "FEOL=true", "--format", "json")) == 0

    listing = json.loads(capsys.readouterr().out)
    (launch,) = launches
    assert b"FEOL    = true" in launch.deck_bytes
    assert listing["deck_file"] == _default_deck(root)
    assert listing["rule_categories"] == ["hvi.2"]
    assert listing["provenance"]["deck"]["content_hash"] == _sha256(_default_deck(root))
    assert listing["provenance"]["deck"]["defines"]["changes"] == [
        {"name": "FEOL", "from": "false", "to": "true", "line": 1}
    ]

    assert main(_list_args(root, "--deck-define", "NOPE=true", "--format", "json")) == 1
    assert "assigns NOPE nowhere" in _error(capsys)


def test_list_rule_categories_text_names_the_define(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    _stub_klayout(monkeypatch, [])

    assert main(_list_args(root, "--deck-define", "FEOL=true")) == 0

    captured = capsys.readouterr()
    assert captured.out == "hvi.2\n"
    assert "deck defines (derived deck launched): FEOL=true" in captured.err


def test_engine_both_passes_the_define_to_the_native_side(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    args = _run_args(
        gds, root, "--deck", "sky130", "--deck-define", "FEOL=true", engine="both"
    )

    assert main(args) == 4

    (launch,) = launches
    assert b"FEOL    = true" in launch.deck_bytes
    result = json.loads(capsys.readouterr().out)
    assert (
        result["reports"]["native"]["provenance"]["deck"]["defines"]["changes"][0][
            "name"
        ]
        == "FEOL"
    )
    assert "defines" not in result["reports"]["curated"]["provenance"]["deck"]

    assert (
        main(
            _run_args(
                gds,
                root,
                "--deck",
                "sky130",
                "--deck-define",
                "NOPE=true",
                engine="both",
            )
        )
        == 1
    )
    assert "assigns NOPE nowhere" in _error(capsys)
    assert len(launches) == 1  # nothing ran for the refused request


def test_engine_both_with_no_native_deck_reports_native_unavailable(
    tmp_path, monkeypatch, capsys
):
    """An install that ships no native deck: there is nothing to override, and
    the cross-check says so (``native_unavailable``) exactly as it does without
    a ``--deck-define`` -- never a launch, never a silent drop."""
    root = _install(tmp_path, "sky130A", sibling=False)
    Path(_default_deck(root)).unlink()
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    code = main(
        _run_args(
            gds, root, "--deck", "sky130", "--deck-define", "FEOL=true", engine="both"
        )
    )

    assert code == 4
    result = json.loads(capsys.readouterr().out)
    assert result["comparison"]["state"] == "native_unavailable"
    assert launches == []


def test_print_deck_hash_names_the_installed_deck_and_validates_the_define(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    args = ["--print-deck-hash", "--format", "json"]

    assert main(_run_args(gds, root, "--deck-define", "FEOL=true", *args)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["content_hash"] == _sha256(_default_deck(root))

    assert main(_run_args(gds, root, "--deck-define", "NOPE=true", *args)) == 1
    assert "assigns NOPE nowhere" in _error(capsys)
    assert launches == []


def test_request_document_defines(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": gds,
                "engine": "klayout",
                "pdk": "sky130A",
                "pdk_root": root,
                "deck_defines": {"FEOL": True},
            }
        ),
        encoding="utf-8",
    )

    assert main(["drc", str(request), "--format", "json"]) == 4

    (launch,) = launches
    assert b"FEOL    = true" in launch.deck_bytes
    assert json.loads(capsys.readouterr().out)["provenance"]["deck"]["defines"]


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ({"deck_defines": ["FEOL=true"]}, "must be a JSON object"),
        ({"deck_defines": {"FEOL": 1}}, "VALUE must be true or false"),
        ({"deck_defines": {"A=B": True}}, "cannot represent one"),
    ],
)
def test_a_malformed_request_define_is_a_clean_error(tmp_path, capsys, field, expected):
    gds = _write_gds(tmp_path / "hvi.gds")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": gds,
                "engine": "klayout",
                **field,
            }
        ),
        encoding="utf-8",
    )

    assert main(["drc", str(request), "--format", "json"]) == 1
    assert expected in _error(capsys)


def test_batch_request_carries_the_defines_to_the_runner(tmp_path, monkeypatch):
    """``--backend batch`` sends one request document for the runner to
    execute; the overrides travel in it as the flag's own field, so the
    runner's ``klt drc`` derives the same deck a local run would -- and a
    runner too old to know the field refuses it as unknown (#11421)."""
    from klayout_tools.cli.drc_cmd import _REQUEST_FIELD_DESTS

    args = argparse.Namespace(
        deck_define=["FEOL=true", "BEOL=false"],
        deck_var=["thr=2"],
        engine="klayout",
        pdk="sky130A",
        pdk_root=None,
        file="hvi.gds",
        **{dest: None for dest in ("repeat", "timeout_s", "top", "deck", "deck_file")},
    )

    request = to_request(args, _REQUEST_FIELD_DESTS)

    assert request["deck_defines"] == {"FEOL": "true", "BEOL": "false"}
    assert request["deck_vars"] == {"thr": "2"}
    assert "deck_defines" not in drc_batch.CALLER_SIDE_FIELDS
    assert "deck_defines" not in drc_batch.REFUSED_PATH_FIELDS

    malformed = argparse.Namespace(**{**vars(args), "deck_define": ["FEOL"]})
    with pytest.raises(DrcError, match="--deck-define must be NAME=VALUE"):
        to_request(malformed, _REQUEST_FIELD_DESTS)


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

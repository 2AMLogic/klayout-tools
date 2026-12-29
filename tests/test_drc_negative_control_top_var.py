"""``--negative-control-top-var``: a deck global naming the top cell must not
pin the known-bad fixture to the real layout's cell (issue #11765).

The control already runs on its own top cell when ``--top`` names one it lacks
(``tests/test_drc_negative_control_top.py``, issue #8218), but it received the
same ``deck_vars``: a deck reading ``$topcell`` then failed on the fixture with
``Cell name <top> not found in input layout``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import drc_klayout_engine as engine_module
from klayout_tools.cli import main
from klayout_tools.cli._drc_batch_cmd import to_request
from klayout_tools.cli.drc_cmd import _REQUEST_FIELD_DESTS
from klayout_tools.cli.parser import create_parser
from klayout_tools.drc import DrcError
from klayout_tools.drc_klayout_engine import run_drc_klayout_engine
from test_drc_klayout_engine import (
    _EDGE_PAIR_RDB,
    _EMPTY_RDB,
    _stub_by_input,
    _write_deck_file,
)
from test_drc_negative_control_top import _write_gds

# The stubbed `subprocess.run` must not swallow provenance's own git probe.
pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _record_globals(monkeypatch) -> dict[str, dict[str, str]]:
    """Stub klayout (clean ``real.gds``, one ``W.1`` on any other input) and
    return the ``-rd`` deck globals each run got, keyed by input file name."""
    _stub_by_input(
        monkeypatch,
        {"real.gds": _EMPTY_RDB, "ctl.gds": _EDGE_PAIR_RDB, "two.gds": _EMPTY_RDB},
    )
    stub = engine_module.subprocess.run
    seen: dict[str, dict[str, str]] = {}

    def recording(cmd, *args, **kwargs):
        if cmd[1:] != ["-v"]:
            pairs = dict(
                cmd[i + 1].split("=", 1) for i, arg in enumerate(cmd) if arg == "-rd"
            )
            name = Path(pairs.pop("input")).name
            pairs.pop("report")
            seen[name] = pairs
        return stub(cmd, *args, **kwargs)

    monkeypatch.setattr(engine_module.subprocess, "run", recording)
    return seen


def _inputs(tmp_path: Path, control_top: str = "NEGCTL") -> tuple[str, str, str]:
    """``real.gds`` (top ``BLOCK``), ``ctl.gds`` and a stub deck, inside a
    repository so a report's ``file`` can be replayed by ``--rerun``."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    return (
        _write_gds(tmp_path / "real.gds", "BLOCK"),
        _write_gds(tmp_path / "ctl.gds", control_top),
        _write_deck_file(tmp_path / "deck.lydrc"),
    )


@pytest.mark.parametrize("top", ["BLOCK", None])
def test_only_the_named_variable_is_repointed(tmp_path, monkeypatch, top):
    seen = _record_globals(monkeypatch)
    real, control, deck = _inputs(tmp_path)

    report = run_drc_klayout_engine(
        real,
        deck,
        top=top,
        # `label` merely happens to hold the top cell's name: left alone.
        deck_vars={"topcell": "BLOCK", "label": "BLOCK", "feol": "true"},
        negative_control=control,
        negative_control_top_var="topcell",
    )

    assert seen["real.gds"] == {"topcell": "BLOCK", "label": "BLOCK", "feol": "true"}
    assert seen["ctl.gds"] == {"topcell": "NEGCTL", "label": "BLOCK", "feol": "true"}
    assert report["provenance"]["deck"]["options"] == seen["real.gds"]
    block = report["negative_control"]
    assert block["deck_vars"] == {"topcell": "NEGCTL"}
    assert block.get("top") == (None if top is None else "NEGCTL")


def test_control_sharing_the_cell_leaves_the_block_unchanged(tmp_path, monkeypatch):
    seen = _record_globals(monkeypatch)
    real, control, deck = _inputs(tmp_path, control_top="BLOCK")
    options = {"deck_vars": {"topcell": "BLOCK"}, "negative_control": control}

    plain = run_drc_klayout_engine(real, deck, **options)
    named = run_drc_klayout_engine(
        real, deck, negative_control_top_var="topcell", **options
    )

    assert named["negative_control"] == plain["negative_control"]
    assert "deck_vars" not in named["negative_control"]
    assert seen["ctl.gds"] == {"topcell": "BLOCK"}


@pytest.mark.parametrize(
    ("top_var", "deck_vars", "message"),
    [
        ("topcell", None, "is not one of this run's deck vars"),
        ("top_cell", {"topcell": "BLOCK"}, "is not one of this run's deck vars"),
        # A rule switch must never be rewritten: the control's findings are
        # execution evidence for the real run's rule selection.
        ("feol", {"topcell": "BLOCK", "feol": "true"}, "does not select a top cell"),
    ],
)
def test_variable_that_does_not_select_the_top_is_refused(
    tmp_path, monkeypatch, top_var, deck_vars, message
):
    seen = _record_globals(monkeypatch)
    real, control, deck = _inputs(tmp_path)

    with pytest.raises(DrcError, match=message) as exc:
        run_drc_klayout_engine(
            real,
            deck,
            deck_vars=deck_vars,
            negative_control=control,
            negative_control_top_var=top_var,
        )

    assert str(exc.value).startswith("--negative-control-top-var ")
    assert seen == {}


def test_control_with_several_tops_keeps_the_variable(tmp_path, monkeypatch):
    seen = _record_globals(monkeypatch)
    real, _, deck = _inputs(tmp_path)
    two = tmp_path / "two.gds"
    layout = engine_module.load_layout(real, DrcError)
    layout.create_cell("OTHER")
    layout.top_cells()[0].name = "NEGCTL"
    layout.write(str(two))

    with pytest.raises(DrcError, match=r"^negative control '.*two\.gds': "):
        run_drc_klayout_engine(
            real,
            deck,
            deck_vars={"topcell": "BLOCK"},
            negative_control=str(two),
            negative_control_top_var="topcell",
        )

    assert seen == {}


@pytest.mark.parametrize("form", ["flags", "request"])
def test_cli_forms_record_and_rerun_as_match(tmp_path, monkeypatch, capsys, form):
    seen = _record_globals(monkeypatch)
    real, control, deck = _inputs(tmp_path)
    if form == "flags":
        argv = [real, "--engine", "klayout", "--deck-file", deck, "--top", "BLOCK"]
        argv += ["--deck-var", "topcell=BLOCK", "--negative-control", control]
        argv += ["--negative-control-top-var", "topcell"]
    else:
        request = tmp_path / "req.json"
        request.write_text(
            json.dumps(
                {
                    "file": "real.gds",
                    "engine": "klayout",
                    "deck_file": "deck.lydrc",
                    "top": "BLOCK",
                    "deck_vars": {"topcell": "BLOCK"},
                    "negative_control": "ctl.gds",
                    "negative_control_top_var": "topcell",
                }
            ),
            encoding="utf-8",
        )
        argv = [str(request)]

    assert main(["drc", *argv, "--format", "json"]) == 4  # clean: coverage_unknown
    saved = tmp_path / "report.json"
    saved.write_text(capsys.readouterr().out, encoding="utf-8")
    seen.clear()

    assert main(["drc", "--check", str(saved), "--rerun", "--format", "json"]) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "match"
    assert replay["fresh"]["negative_control"]["deck_vars"] == {"topcell": "NEGCTL"}
    assert seen["ctl.gds"] == {"topcell": "NEGCTL"}


def test_rerun_replays_a_deck_define_alongside_the_variable(
    tmp_path, monkeypatch, capsys
):
    """Both are recorded native options (#11721, #11765); a rerun needs both."""
    seen = _record_globals(monkeypatch)
    real, control, deck = _inputs(tmp_path)
    _write_deck_file(Path(deck), "FEOL = false\n")
    argv = ["drc", real, "--engine", "klayout", "--deck-file", deck, "--top", "BLOCK"]
    argv += ["--deck-var", "topcell=BLOCK", "--deck-define", "FEOL=true"]
    argv += ["--negative-control", control, "--negative-control-top-var", "topcell"]

    assert main([*argv, "--format", "json"]) == 4  # clean: coverage_unknown
    saved = tmp_path / "report.json"
    saved.write_text(capsys.readouterr().out, encoding="utf-8")
    seen.clear()

    assert main(["drc", "--check", str(saved), "--rerun", "--format", "json"]) == 0
    fresh = json.loads(capsys.readouterr().out)["fresh"]
    assert fresh["provenance"]["deck"]["defines"]["changes"][0]["to"] == "true"
    assert fresh["negative_control"]["deck_vars"] == {"topcell": "NEGCTL"}
    assert seen["ctl.gds"] == {"topcell": "NEGCTL"}


def test_crosscheck_forwards_the_variable_to_the_native_side(
    tmp_path, monkeypatch, capsys
):
    seen = _record_globals(monkeypatch)
    real, control, deck = _inputs(tmp_path)
    argv = ["drc", real, "--engine", "both", "--deck", "sky130", "--deck-file", deck]
    argv += ["--deck-var", "topcell=BLOCK", "--negative-control", control]
    argv += ["--negative-control-top-var", "topcell", "--format", "json"]

    main(argv)

    report = json.loads(capsys.readouterr().out)
    native = report["reports"]["native"]
    assert native["negative_control"]["deck_vars"] == {"topcell": "NEGCTL"}
    assert seen["ctl.gds"] == {"topcell": "NEGCTL"}


def test_rerun_refuses_a_malformed_recorded_variable(tmp_path, monkeypatch, capsys):
    _record_globals(monkeypatch)
    real, control, deck = _inputs(tmp_path)
    report = run_drc_klayout_engine(real, deck, negative_control=control)
    report["negative_control"]["deck_vars"] = {"a": "1", "b": "2"}
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report), encoding="utf-8")

    assert main(["drc", "--check", str(saved), "--rerun", "--format", "json"]) == 1
    assert "negative_control.deck_vars" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["--engine", "klayout", "--deck-file", "deck.lydrc"],
            "requires --negative-control <layout>",
        ),
        (
            ["--deck", "sky130", "--negative-control", "ctl.gds"],
            "requires --engine klayout or both",
        ),
    ],
)
def test_cli_refuses_the_flag_where_it_cannot_apply(tmp_path, capsys, argv, message):
    real, _, _ = _inputs(tmp_path)

    code = main(["drc", real, *argv, "--negative-control-top-var", "topcell"])

    assert code == 1
    assert f"--negative-control-top-var {message}" in capsys.readouterr().err


def test_batch_request_carries_the_field():
    args = create_parser().parse_args(
        ["drc", "real.gds", "--negative-control-top-var", "topcell"]
    )

    request = to_request(args, _REQUEST_FIELD_DESTS)

    assert request["negative_control_top_var"] == "topcell"


@pytest.mark.skipif(
    shutil.which("klayout") is None, reason="needs the klayout application"
)
def test_real_klayout_topcell_deck_checks_both_layouts(tmp_path):
    """The issue's reproduction: a deck that does ``source($input, $topcell)``."""
    real = _write_gds(tmp_path / "real.gds", "BLOCK")  # a 0.1 um wide box
    control = _write_gds(tmp_path / "ctl.gds", "NEGCTL")
    deck = _write_deck_file(
        tmp_path / "deck.drc",
        "source($input, $topcell)\n"
        'report("r", $report)\n'
        'input(1, 0).width(0.2.um).output("W.1", "width")\n',
    )
    options = {"deck_vars": {"topcell": "BLOCK"}, "negative_control": control}

    with pytest.raises(DrcError, match="Cell name BLOCK not found"):
        run_drc_klayout_engine(real, deck, **options)
    report = run_drc_klayout_engine(
        real, deck, negative_control_top_var="topcell", **options
    )

    assert report["negative_control"]["rules_found"] == ["W.1"]
    assert report["negative_control"]["deck_vars"] == {"topcell": "NEGCTL"}
    assert [v["cell"] for v in report["violations"]] == ["BLOCK"]

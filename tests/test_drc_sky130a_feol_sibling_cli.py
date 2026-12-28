"""The sky130A ``--deck-var feol=true`` opt-in through the ``klt drc`` CLI
(issue #9294): the launch, its provenance, ``--check --rerun``, the
rule-category listing and the real binary on the installed decks.

Deck resolution itself is covered by
``tests/test_drc_sky130a_feol_sibling_deck.py``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import klayout_tools.drc_klayout_launch as launch_module
from helpers.subprocess_fakes import fake_completed
from klayout_tools import pdk
from klayout_tools.cli import main
from klayout_tools.pdk_native_drc import native_drc_sibling_deck
from test_drc_klayout_engine import _write_gds
from test_drc_sky130a_feol_sibling_deck import _install, _sibling

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: A finding-free report declaring one category: what KLayout writes for a
#: deck whose rule reached ``output(...)`` and matched nothing.
_CATEGORIES_RDB = """<?xml version="1.0" encoding="utf-8"?>
<report-database>
 <description>stub</description>
 <categories>
  <category>
   <name>capm.1</name>
   <description>min. capm width</description>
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


def _stub_klayout(monkeypatch, calls: list) -> None:
    """Stand in for ``klayout -b -r <deck>``: record each deck launch and
    write a finding-free report declaring ``capm.1``."""

    def fake_run(cmd, capture_output, text, timeout, *, errors=None):
        if not any(a.startswith("report=") for a in cmd):
            return fake_completed(stdout="KLayout 0.30.12\n")  # the `-v` probe
        calls.append(list(cmd))
        report_arg = next(a for a in cmd if a.startswith("report="))
        Path(report_arg.split("=", 1)[1]).write_text(_CATEGORIES_RDB, encoding="utf-8")
        return fake_completed()

    monkeypatch.setattr(launch_module.subprocess, "run", fake_run)


def _deck(cmd: list[str]) -> str:
    return cmd[cmd.index("-r") + 1]


def _deck_globals(cmd: list[str]) -> dict[str, str]:
    """The ``-rd name=value`` globals beyond the ``input``/``report`` pair."""
    tail = cmd[cmd.index("-r") + 2 :]
    return dict(
        a.split("=", 1)
        for a in tail
        if "=" in a and not a.startswith(("input=", "report="))
    )


def _run_args(gds: str, root: str, *extra: str) -> list[str]:
    return [
        "drc",
        gds,
        "--engine",
        "klayout",
        "--pdk",
        "sky130A",
        "--pdk-root",
        root,
        "--format",
        "json",
        *extra,
    ]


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
        "--format",
        "json",
        *extra,
    ]


def _mim_gds(tmp_path: Path) -> str:
    """The issue's control: a 0.50 x 0.50 um box on capm (89/44), below the
    sibling deck's 1.0 um ``capm.1`` minimum width."""
    return _write_gds(tmp_path / "mim.gds", layer=(89, 44), box=(0, 0, 500, 500))


def test_cli_opt_in_runs_the_sibling_with_the_effective_options(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    calls: list = []
    _stub_klayout(monkeypatch, calls)
    gds = _mim_gds(tmp_path)

    code = main(_run_args(gds, root, "--top", "TOP", "--deck-var", "feol=true"))

    assert code == 4
    (cmd,) = calls
    assert _deck(cmd) == _sibling(root)
    assert _deck_globals(cmd) == {"beol": "true", "offgrid": "true", "feol": "true"}
    report = json.loads(capsys.readouterr().out)
    assert report["deck"].endswith("sky130A_mr.drc")
    assert report["provenance"]["deck"]["name"] == "sky130A_mr.drc"
    assert report["provenance"]["deck"]["options"] == {
        "beol": "true",
        "offgrid": "true",
        "feol": "true",
    }
    assert "native_deck" not in report


def test_cli_opt_in_matches_an_explicit_sibling_run_with_the_same_options(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    calls: list = []
    _stub_klayout(monkeypatch, calls)
    gds = _mim_gds(tmp_path)

    assert main(_run_args(gds, root, "--deck-var", "feol=true")) == 4
    opt_in = json.loads(capsys.readouterr().out)
    assert (
        main(
            _run_args(
                gds,
                root,
                "--deck-file",
                _sibling(root),
                "--deck-var",
                "feol=true",
                "--deck-var",
                "beol=true",
                "--deck-var",
                "offgrid=true",
            )
        )
        == 4
    )
    explicit = json.loads(capsys.readouterr().out)

    opt_in_cmd, explicit_cmd = calls
    assert _deck(opt_in_cmd) == _deck(explicit_cmd)
    assert _deck_globals(opt_in_cmd) == _deck_globals(explicit_cmd)
    assert opt_in["deck"] == explicit["deck"]
    assert opt_in["provenance"]["deck"] == explicit["provenance"]["deck"]


def test_cli_feol_false_keeps_the_default_deck(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    calls: list = []
    _stub_klayout(monkeypatch, calls)
    gds = _mim_gds(tmp_path)

    code = main(_run_args(gds, root, "--deck-var", "feol=false"))

    assert code == 4
    (cmd,) = calls
    assert _deck(cmd).endswith("sky130A.lydrc")
    assert _deck_globals(cmd) == {"feol": "false"}
    report = json.loads(capsys.readouterr().out)
    assert report["provenance"]["deck"]["options"] == {"feol": "false"}


def test_request_document_feol_opts_in(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    calls: list = []
    _stub_klayout(monkeypatch, calls)
    gds = _mim_gds(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": gds,
                "engine": "klayout",
                "pdk": "sky130A",
                "pdk_root": root,
                "deck_vars": {"feol": True},
            }
        ),
        encoding="utf-8",
    )

    code = main(["drc", str(request), "--format", "json"])

    assert code == 4
    (cmd,) = calls
    assert _deck(cmd) == _sibling(root)
    assert _deck_globals(cmd) == {"beol": "true", "offgrid": "true", "feol": "true"}


def test_cli_opt_in_without_a_sibling_fails_before_any_launch(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A", sibling=False)
    calls: list = []
    _stub_klayout(monkeypatch, calls)
    gds = _mim_gds(tmp_path)

    code = main(_run_args(gds, root, "--deck-var", "feol=true"))

    assert code == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "sky130A_mr.drc" in message and "--deck-file" in message
    assert calls == []


def test_check_rerun_replays_the_sibling_with_its_recorded_options(
    tmp_path, monkeypatch, capsys
):
    """The report records the sibling and the *effective* options, which is
    all ``--check --rerun`` replays: no second selection step to drift."""
    root = _install(tmp_path / "pdk", "sky130A")
    (tmp_path / ".git").mkdir()
    calls: list = []
    _stub_klayout(monkeypatch, calls)
    gds = _mim_gds(tmp_path)

    assert main(_run_args(gds, root, "--deck-var", "feol=true")) == 4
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

    run_cmd, rerun_cmd = calls
    assert _deck(rerun_cmd) == _deck(run_cmd) == _sibling(root)
    assert _deck_globals(rerun_cmd) == _deck_globals(run_cmd)


def test_cli_list_rule_categories_shares_the_selection(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    calls: list = []
    _stub_klayout(monkeypatch, calls)

    code = main(_list_args(root, "--pdk", "sky130A", "--deck-var", "feol=true"))

    assert code == 0
    listing = json.loads(capsys.readouterr().out)
    assert listing["deck_file"] == _sibling(root)
    assert listing["deck_vars"] == {"beol": "true", "offgrid": "true", "feol": "true"}
    assert listing["rule_categories"] == ["capm.1"]
    assert _deck_globals(calls[0]) == listing["deck_vars"]


def test_cli_list_rule_categories_without_a_sibling_fails_the_same_way(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A", sibling=False)
    calls: list = []
    _stub_klayout(monkeypatch, calls)

    code = main(_list_args(root, "--pdk", "sky130A", "--deck-var", "feol=true"))

    assert code == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "sky130A_mr.drc" in message and "--deck-file" in message
    assert calls == []


# --------------------------------------------------------------------------- #
# Live: the real binary on the real sky130A decks (skipped without either)
# --------------------------------------------------------------------------- #


def _live_install() -> tuple[str, str] | None:
    """``(pdk_root, sibling_deck)`` of the installed sky130A
    ``sky130A_mr.drc``, or ``None`` when the live tier cannot run; never
    raises.

    The probe finds the install through whatever this host provides
    (``$PDK_ROOT``, a ciel store, a conventional prefix), but the autouse
    fixture above clears ``$PDK_ROOT`` for every test. A live CLI call that
    discovered its install the same way would search different places than
    this probe did, so the live tests pass the root found here as
    ``--pdk-root``: the install they run against is the one they probed.
    """
    if shutil.which("klayout") is None:
        return None
    try:
        root = pdk.find_pdk(variant="sky130A")["root"]
        deck = native_drc_sibling_deck("sky130A_mr.drc", variant="sky130A", root=root)
    except pdk.PdkNotFoundError:
        return None
    return None if deck is None else (root, deck)


_LIVE_INSTALL = _live_install()


@pytest.fixture
def live_install() -> tuple[str, str]:
    """``(pdk_root, sibling_deck)``; skips without klayout or an install."""
    if _LIVE_INSTALL is None:
        pytest.skip("no klayout binary and/or sky130A install")
    return _LIVE_INSTALL


def test_live_undersized_mim_is_flagged_only_through_the_opt_in(
    tmp_path, capsys, live_install
):
    root, _sibling = live_install
    gds = _mim_gds(tmp_path)
    exits = {}

    def run(label: str, *extra: str) -> dict:
        exits[label] = main(_run_args(gds, root, "--top", "TOP", *extra))
        return json.loads(capsys.readouterr().out)

    default = run("unset")
    off = run("false", "--deck-var", "feol=false")
    opt_in = run("true", "--deck-var", "feol=true")

    assert exits == {"unset": 4, "false": 4, "true": 3}
    for report in (default, off):
        assert report["provenance"]["deck"]["name"] == "sky130A.lydrc"
        assert report["violation_count"] == 0
    assert opt_in["provenance"]["deck"]["name"] == "sky130A_mr.drc"
    assert opt_in["provenance"]["deck"]["options"] == {
        "beol": "true",
        "offgrid": "true",
        "feol": "true",
    }
    assert opt_in["rule_counts"]["capm.1"] >= 1
    assert "capm.1" in opt_in["coverage"]["checked"]


def test_live_opt_in_matches_an_explicit_sibling_run(tmp_path, capsys, live_install):
    root, sibling = live_install
    gds = _mim_gds(tmp_path)

    def run(*extra: str) -> tuple[int, dict]:
        code = main(_run_args(gds, root, "--top", "TOP", *extra))
        return code, json.loads(capsys.readouterr().out)

    opt_in_code, opt_in = run("--deck-var", "feol=true")
    explicit_code, explicit = run(
        "--deck-file",
        sibling,
        "--deck-var",
        "feol=true",
        "--deck-var",
        "beol=true",
        "--deck-var",
        "offgrid=true",
    )

    assert (opt_in_code, explicit_code) == (3, 3)
    assert opt_in["provenance"]["deck"] == explicit["provenance"]["deck"]
    assert opt_in["rule_counts"] == explicit["rule_counts"]

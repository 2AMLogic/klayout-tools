"""``klt lvs --engine klayout-runset`` records its ``deck_file`` echoes as
``$PDK_ROOT/<relative>`` when the runset sits inside a PDK install (issue
#8493), and ``--check``/``--check --rerun`` (and ``klt signoff``'s re-hash)
place that token again on the verifying host. Fixtures:
``tests/helpers/lvs_runset_fixtures.py``."""

from __future__ import annotations

import json
import os

import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from helpers.pdk_install_fixtures import isolate_pdk_search_space
from klayout_tools import pdk, runset_launch, signoff_runset
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

RELATIVE = "sky130A/libs.tech/klayout/tech/lvs/sky130.lvs"
TOKEN = f"$PDK_ROOT/{RELATIVE}"
TOKEN_ECHOES = {"deck_file": TOKEN, "runset": TOKEN}


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


def _request(tmp_path, deck_file: str) -> str:
    fx.make_gds(str(tmp_path / "l.gds"), 1)
    (tmp_path / "ref.sp").write_text(fx.SPICE_ONE)
    return json.dumps(
        {
            "engine": "klayout-runset",
            "layout": {"file": str(tmp_path / "l.gds")},
            "reference": {"netlist": str(tmp_path / "ref.sp")},
            "deck_file": deck_file,
        }
    )


def _installed_runset(tmp_path, monkeypatch) -> str:
    """A runset inside an isolated install that ``$PDK_ROOT`` names; returns
    the deck's real path."""
    isolate_pdk_search_space(monkeypatch, tmp_path)
    root = tmp_path / "pdk_install"
    deck = root / RELATIVE
    deck.parent.mkdir(parents=True)
    deck.write_text("# runset\n")
    monkeypatch.setenv("PDK_ROOT", str(root))
    return str(deck)


def _echoes(report: dict) -> dict:
    return {
        "deck_file": report["deck_file"],
        "runset": report["provenance"]["runset"]["deck_file"],
    }


@pytest.mark.parametrize("install", ["environment", "store"])
def test_runset_deck_inside_a_pdk_install_is_tokenised(
    tmp_path, monkeypatch, fake_klayout, install
):
    deck = _installed_runset(tmp_path, monkeypatch)
    if install == "store":
        monkeypatch.setenv("PDK_ROOT", str(tmp_path / "unrelated"))
        monkeypatch.setattr(pdk, "STORE_DIRS", [str(tmp_path / "pdk_install")])
    report = run_lvs(_request(tmp_path, deck))
    assert report["status"] == "match"
    assert _echoes(report) == TOKEN_ECHOES
    assert fake_klayout["cmd"][fake_klayout["cmd"].index("-r") + 1] == deck
    assert report["provenance"]["runset"]["content_hash"] == runset_launch.sha_prefixed(
        deck
    )


def test_runset_outside_any_pdk_install_stays_absolute(
    tmp_path, monkeypatch, fake_klayout
):
    _installed_runset(tmp_path, monkeypatch)
    deck = tmp_path / "pdk.lvs"
    deck.write_text("# runset\n")
    report = run_lvs(_request(tmp_path, str(deck)))
    assert _echoes(report) == {"deck_file": str(deck), "runset": str(deck)}


def test_relative_deck_file_inside_the_install_echoes_the_caller_form(
    tmp_path, monkeypatch, fake_klayout
):
    """Issue #5795 is unchanged: a relative ``--deck-file`` is echoed as
    written, so it is never tokenised."""
    _installed_runset(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    request = json.loads(_request(tmp_path, "unused"))
    request.pop("deck_file")
    given = f"pdk_install/{RELATIVE}"
    report = run_lvs(json.dumps(request), deck_file=given)
    assert _echoes(report) == {"deck_file": given, "runset": given}


def test_check_and_rerun_place_the_token_after_relocation(
    tmp_path, monkeypatch, fake_klayout
):
    deck = _installed_runset(tmp_path, monkeypatch)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(run_lvs(_request(tmp_path, deck))))
    moved = tmp_path / "relocated"
    os.rename(tmp_path / "pdk_install", moved)
    monkeypatch.setenv("PDK_ROOT", str(moved))

    assert check_lvs_report(str(path))["status"] == "match"
    replay = rerun_lvs_report(str(path))
    assert replay["status"] == "match", replay["drift"]
    assert _echoes(replay["fresh"]) == TOKEN_ECHOES


def test_cli_relocates_a_runset_shared_between_variants(
    tmp_path, monkeypatch, fake_klayout, capsys
):
    _installed_runset(tmp_path, monkeypatch)
    root = tmp_path / "pdk_install"
    shared = root / "shared-runsets" / "common.lvs"
    shared.parent.mkdir()
    shared.write_text("# shared runset\n")
    request = tmp_path / "request.json"
    request.write_text(_request(tmp_path, str(shared)))
    report = tmp_path / "report.json"
    assert main(["lvs", str(request), "--format", "json", "-o", str(report)]) == 0
    token = "$PDK_ROOT/shared-runsets/common.lvs"
    assert _echoes(json.loads(report.read_text())) == {
        "deck_file": token,
        "runset": token,
    }

    moved = tmp_path / "relocated"
    root.rename(moved)
    monkeypatch.setenv("PDK_ROOT", str(moved))
    capsys.readouterr()
    assert main(["lvs", "--check", str(report), "--rerun", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_check_without_a_root_names_the_token_not_found(
    tmp_path, monkeypatch, fake_klayout
):
    deck = _installed_runset(tmp_path, monkeypatch)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(run_lvs(_request(tmp_path, deck))))
    monkeypatch.delenv("PDK_ROOT")

    result = check_lvs_report(str(path))
    assert result["status"] == "unverifiable"
    runset = next(
        c for c in result["checks"] if c["field"] == "provenance.runset.content_hash"
    )
    assert runset["actual"] is None
    assert runset["input_not_found"]["path"] == TOKEN
    assert runset["input_not_found"]["resolved"] == TOKEN
    # A token no root could place is not a path anchored on the cwd, so the
    # anchor explanation issue #10218 added for plain paths stays away (#8493).
    assert runset["input_not_found"]["hint"] is None
    with pytest.raises(LvsError, match="deck_file not found"):
        rerun_lvs_report(str(path))


def test_portable_paths_does_not_rewrite_the_token_again(
    tmp_path, monkeypatch, fake_klayout
):
    deck = _installed_runset(tmp_path, monkeypatch)
    request = json.loads(_request(tmp_path, deck))
    request["portable_paths"] = True
    assert _echoes(run_lvs(json.dumps(request))) == TOKEN_ECHOES


def test_signoff_runset_rehash_places_the_token(tmp_path, monkeypatch, fake_klayout):
    deck = _installed_runset(tmp_path, monkeypatch)
    report = run_lvs(_request(tmp_path, deck))
    digest = report["provenance"]["runset"]["content_hash"]
    monkeypatch.setitem(signoff_runset.PINNED_RUNSETS, digest, {"commit": "abc123"})
    assert signoff_runset.check_runset(report) == (None, False)
    monkeypatch.delenv("PDK_ROOT")
    assert signoff_runset.check_runset(report) == (None, True)

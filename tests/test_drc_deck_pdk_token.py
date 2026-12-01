"""``klt drc --engine klayout`` records the deck it ran as ``$PDK_ROOT/<rel>``
when the script sits inside the resolved PDK root (issue #8493), whether the
root came from ``--pdk-root`` or from ``$PDK_ROOT``, and ``--check`` /
``--check --rerun`` place that token again on the verifying host -- from the
same install or from a relocated one. Modelled on
``tests/test_lvs_pin_order_portability.py``."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from klayout_tools import drc_klayout_selection, pdk
from klayout_tools.cli import main
from klayout_tools.drc import DrcError, check_drc_report, rerun_drc_report
from klayout_tools.pdk_root_token import resolve_pdk_root_token, tokenise_pdk_path
from test_drc_gf180mcu_native_deck import _install, _stub_family_install
from test_drc_klayout_engine import _stub_klayout_drc_subprocess, _write_gds

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

RELATIVE = "gf180mcuD/libs.tech/klayout/tech/drc/gf180mcu.drc"
TOKEN = f"$PDK_ROOT/{RELATIVE}"
TOKEN_LEAVES = {"deck": TOKEN, "native": TOKEN}


@pytest.fixture
def family_install(tmp_path, monkeypatch):
    """An isolated gf180mcuD install holding only the family main script, the
    klayout subprocess stubbed and the registry probe disengaged."""
    isolate_pdk_search_space(monkeypatch, tmp_path)
    monkeypatch.setattr(drc_klayout_selection, "_registry", lambda *args: None)
    _stub_klayout_drc_subprocess(monkeypatch)
    return _stub_family_install(tmp_path, monkeypatch, "gf180mcuD")


def _layout(tmp_path: Path) -> str:
    return _write_gds(tmp_path / "chip.gds")


def _run(
    tmp_path: Path,
    layout: str,
    *flags: str,
    engine: str = "klayout",
    name: str = "report.json",
    code: int | None = 4,
) -> dict:
    """A fresh report written with ``-o`` (exit 4: the stub declares no rule)."""
    out = tmp_path / name
    exit_code = main(
        ["drc", layout, "--engine", engine, "--format", "json", "-o", str(out), *flags]
    )
    assert code is None or exit_code == code, out.read_text()
    return json.loads(out.read_text())


def _leaves(report: dict) -> dict:
    return {"deck": report["deck"], "native": report["native_deck"]["deck_file"]}


def _produce(tmp_path: Path, layout: str, root: str) -> str:
    _run(tmp_path, layout, "--pdk", "gf180mcuD", "--pdk-root", root)
    return str(tmp_path / "report.json")


def test_flag_root_and_env_root_write_identical_token_leaves(
    tmp_path, monkeypatch, family_install
):
    layout = _layout(tmp_path)
    with_flag = _run(
        tmp_path, layout, "--pdk", "gf180mcuD", "--pdk-root", family_install
    )
    monkeypatch.setenv("PDK_ROOT", family_install)
    with_env = _run(tmp_path, layout, "--pdk", "gf180mcuD", name="env.json")
    assert _leaves(with_flag) == _leaves(with_env) == TOKEN_LEAVES
    assert with_flag["provenance"]["pdk"]["source"] == "--pdk-root flag"
    assert with_env["provenance"]["pdk"]["source"] == "PDK_ROOT environment variable"
    assert {k: v for k, v in with_flag.items() if k != "provenance"} == {
        k: v for k, v in with_env.items() if k != "provenance"
    }


def test_the_launch_still_ran_the_real_path(tmp_path, monkeypatch, family_install):
    commands = []
    _stub_klayout_drc_subprocess(monkeypatch, captured_cmds=commands)
    report = _run(
        tmp_path, _layout(tmp_path), "--pdk", "gf180mcuD", "--pdk-root", family_install
    )
    (command,) = commands
    assert command[command.index("-r") + 1] == os.path.join(family_install, RELATIVE)
    assert report["provenance"]["deck"]["content_hash"].startswith("sha256:")


def test_deck_outside_the_root_stays_absolute(tmp_path, family_install):
    elsewhere = tmp_path / "elsewhere" / "x.drc"
    elsewhere.parent.mkdir()
    elsewhere.write_text("# stub\n")
    report = _run(
        tmp_path,
        _layout(tmp_path),
        "--pdk",
        "gf180mcuD",
        "--pdk-root",
        family_install,
        "--deck-file",
        str(elsewhere),
    )
    assert report["deck"] == str(elsewhere)
    assert "native_deck" not in report


def test_deck_file_inside_the_root_is_tokenised(tmp_path, family_install):
    inside = Path(family_install) / "gf180mcuD/libs.tech/klayout/tech/drc/custom.drc"
    inside.write_text("# stub\n")
    report = _run(
        tmp_path,
        _layout(tmp_path),
        "--pdk",
        "gf180mcuD",
        "--pdk-root",
        family_install,
        "--deck-file",
        str(inside),
    )
    assert report["deck"] == "$PDK_ROOT/gf180mcuD/libs.tech/klayout/tech/drc/custom.drc"
    assert "native_deck" not in report


def test_symlinked_root_tokenises_against_its_target(tmp_path, family_install):
    link = tmp_path / "pdk-link"
    link.symlink_to(family_install, target_is_directory=True)
    report = _run(
        tmp_path, _layout(tmp_path), "--pdk", "gf180mcuD", "--pdk-root", str(link)
    )
    assert _leaves(report) == TOKEN_LEAVES


def test_without_pdk_flags_the_deck_install_still_tokenises(
    tmp_path, monkeypatch, family_install
):
    """No ``--pdk``/``--pdk-root``: ``provenance.pdk`` stays ``null`` as ever,
    but the deck ``$PDK_ROOT``/``$PDK`` resolved is still recorded as a token
    and replays from the environment."""
    monkeypatch.setenv("PDK_ROOT", family_install)
    monkeypatch.setenv("PDK", "gf180mcuD")
    layout = _layout(tmp_path)
    report = _run(tmp_path, layout)
    assert _leaves(report) == TOKEN_LEAVES
    assert report["provenance"]["pdk"] is None
    saved = str(tmp_path / "report.json")
    assert check_drc_report(saved, input_path=layout)["status"] == "match"
    assert rerun_drc_report(saved, input_path=layout)["status"] == "match"


def test_same_root_family_script_control_replays(tmp_path, monkeypatch, family_install):
    """The issue's same-root control: a family-script run that loaded no macro
    replays its whole ``native_deck`` block, so the only thing a relocation
    adds is placing the token."""
    monkeypatch.setenv("PDK_ROOT", family_install)
    layout = _layout(tmp_path)
    committed = _run(
        tmp_path, layout, "--pdk", "gf180mcuD", "--pdk-root", family_install
    )
    saved = str(tmp_path / "report.json")
    assert check_drc_report(saved, input_path=layout)["status"] == "match"
    replay = rerun_drc_report(saved, input_path=layout)
    assert replay["status"] == "match", replay["drift"]
    assert replay["fresh"]["native_deck"] == committed["native_deck"]
    assert replay["fresh"]["deck"] == TOKEN


def test_manager_layout_replays_the_committed_token_after_relocation(
    tmp_path, monkeypatch
):
    """A ciel/volare-style install: ``$PDK_ROOT/gf180mcuD`` is a symlink into
    ``<manager>/gf180mcu/versions/<sha>/``, so the token runs through the real
    tree. The replay must recover that same root from the token, not the
    version directory an ancestor walk would stop at."""
    isolate_pdk_search_space(monkeypatch, tmp_path)
    monkeypatch.setattr(drc_klayout_selection, "_registry", lambda *args: None)
    _stub_klayout_drc_subprocess(monkeypatch)
    real = tmp_path / "pdk_install" / "ciel/gf180mcu/versions/abc/gf180mcuD"
    deck = real / "libs.tech/klayout/tech/drc/gf180mcu.drc"
    deck.parent.mkdir(parents=True)
    deck.write_text("# stub\n")
    link = tmp_path / "pdk_install" / "gf180mcuD"
    link.symlink_to(os.path.relpath(real, link.parent), target_is_directory=True)
    layout = _layout(tmp_path)
    root = str(tmp_path / "pdk_install")
    committed = _run(tmp_path, layout, "--pdk", "gf180mcuD", "--pdk-root", root)
    through_real = (
        "$PDK_ROOT/ciel/gf180mcu/versions/abc/gf180mcuD/" + RELATIVE.partition("/")[2]
    )
    assert _leaves(committed) == {"deck": through_real, "native": through_real}

    moved = tmp_path / "relocated"
    os.rename(tmp_path / "pdk_install", moved)
    monkeypatch.setenv("PDK_ROOT", str(moved))
    saved = str(tmp_path / "report.json")
    assert check_drc_report(saved, input_path=layout)["status"] == "match"
    replay = rerun_drc_report(saved, input_path=layout)
    assert replay["status"] == "match", replay["drift"]
    assert replay["fresh"]["deck"] == through_real


def test_variant_named_deck_replays_from_a_relocated_mount(tmp_path, monkeypatch):
    isolate_pdk_search_space(monkeypatch, tmp_path)
    monkeypatch.setattr(drc_klayout_selection, "_registry", lambda *args: None)
    root = _install(tmp_path, "sky130A", ("sky130A.lydrc",))
    _stub_klayout_drc_subprocess(monkeypatch)
    monkeypatch.setenv("PDK_ROOT", root)
    layout = _layout(tmp_path)
    report = _run(tmp_path, layout, "--pdk", "sky130A")
    token = "$PDK_ROOT/" + os.path.relpath(
        pdk.drc_deck_file(variant="sky130A", root=root), root
    )
    assert (report["deck"], "native_deck" in report) == (token, False)
    saved = str(tmp_path / "report.json")
    os.rename(root, tmp_path / "relocated")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "relocated"))
    assert check_drc_report(saved, input_path=layout)["status"] == "match"
    replay = rerun_drc_report(saved, input_path=layout)
    assert replay["status"] == "match", replay["drift"]


@pytest.mark.parametrize("via", ["env", "flag"])
def test_relocated_mount_verifies_from_env_or_flag(
    tmp_path, monkeypatch, family_install, via
):
    layout = _layout(tmp_path)
    saved = _produce(tmp_path, layout, family_install)
    moved = tmp_path / "relocated"
    os.rename(family_install, moved)
    monkeypatch.setenv(
        "PDK_ROOT", str(tmp_path / "unrelated") if via == "flag" else str(moved)
    )
    root = {"env": None, "flag": str(moved)}[via]

    assert (
        check_drc_report(saved, input_path=layout, pdk_root=root)["status"] == "match"
    )
    replay = rerun_drc_report(saved, input_path=layout, pdk_root=root)
    assert replay["status"] == "match", replay["drift"]
    assert replay["fresh"]["deck"] == TOKEN
    assert replay["fresh"]["provenance"]["pdk"]["source"] == "--pdk-root flag"


def test_token_no_root_can_place_is_the_deck_not_found_diagnostic(
    tmp_path, family_install
):
    layout = _layout(tmp_path)
    saved = _produce(tmp_path, layout, family_install)
    check = next(
        c
        for c in check_drc_report(saved, input_path=layout)["checks"]
        if c["field"] == "provenance.deck.content_hash"
    )
    assert (check["match"], check["actual"]) == (False, None)
    assert check["deck_not_found"]["recorded"] == TOKEN
    assert check["deck_not_found"]["resolved"] == TOKEN
    assert "$PDK_ROOT" in check["deck_not_found"]["hint"]
    with pytest.raises(DrcError, match="deck not found"):
        rerun_drc_report(saved, input_path=layout)


def test_report_written_before_tokenisation_still_verifies(tmp_path, family_install):
    layout = _layout(tmp_path)
    committed = _run(
        tmp_path, layout, "--pdk", "gf180mcuD", "--pdk-root", family_install
    )
    real = os.path.join(family_install, RELATIVE)
    committed["deck"] = real
    committed["native_deck"]["deck_file"] = real
    saved = str(tmp_path / "legacy.json")
    Path(saved).write_text(json.dumps(committed))
    assert check_drc_report(saved, input_path=layout)["status"] == "match"
    replay = rerun_drc_report(saved, input_path=layout)
    assert [d["field"] for d in replay["drift"]] == ["deck", "native_deck.deck_file"]
    assert replay["fresh"]["deck"] == TOKEN


def test_crosscheck_envelope_agrees_with_its_native_side(tmp_path, family_install):
    report = _run(
        tmp_path,
        _layout(tmp_path),
        "--deck",
        "gf180mcu",
        "--pdk",
        "gf180mcuD",
        "--pdk-root",
        family_install,
        engine="both",
        code=None,
    )
    native = report["reports"]["native"]
    assert report["reports"]["curated"]["deck"] == "gf180mcu"
    assert _leaves(native) == TOKEN_LEAVES
    for key, value in report["native_deck"].items():
        assert native["native_deck"][key] == value


def test_crosscheck_keeps_selected_deck_when_native_engine_cannot_start(tmp_path):
    root = _install(tmp_path, "gf180mcuD", ("gf180mcu.drc",))
    missing_binary = tmp_path / "missing-klayout"
    report = _run(
        tmp_path,
        _layout(tmp_path),
        "--deck",
        "gf180mcu",
        "--pdk",
        "gf180mcuD",
        "--pdk-root",
        root,
        "--klayout-binary",
        str(missing_binary),
        engine="both",
    )

    assert report["reports"]["native"] is None
    assert report["reports"]["curated"]["deck"] == "gf180mcu"
    assert str(missing_binary) in report["comparison"]["error"]["message"]
    assert report["native_deck"]["variant"] == "gf180mcuD"
    assert report["native_deck"]["deck_file"] == str(Path(root) / RELATIVE)


def test_curated_report_is_unchanged(tmp_path, family_install):
    report = _run(
        tmp_path,
        _layout(tmp_path),
        "--deck",
        "gf180mcu",
        "--pdk",
        "gf180mcuD",
        "--pdk-root",
        family_install,
        engine="curated",
    )
    assert report["deck"] == "gf180mcu"
    assert "native_deck" not in report and "engine" not in report


def test_cli_check_and_rerun_exit_codes(tmp_path, monkeypatch, family_install, capsys):
    monkeypatch.setenv("PDK_ROOT", family_install)
    layout = _layout(tmp_path)
    saved = _produce(tmp_path, layout, family_install)
    check = ["drc", layout, "--check", saved, "--format", "json"]
    assert main(check) == 0
    assert main([*check, "--pdk-root", family_install]) == 0
    assert main([*check, "--rerun"]) == 0
    moved = tmp_path / "relocated"
    os.rename(family_install, moved)
    capsys.readouterr()
    assert main([*check, "--rerun", "--pdk-root", str(moved)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"
    assert main(check) == 3
    assert main([*check, "--pdk-root", str(tmp_path / "gone")]) == 3


def test_token_helpers_edge_cases(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "x.drc").write_text("# stub\n")
    missing = tmp_path / "missing"
    assert tokenise_pdk_path(str(root), str(root)) == "$PDK_ROOT"
    assert tokenise_pdk_path(str(root / "x.drc"), str(root)) == "$PDK_ROOT/x.drc"
    assert tokenise_pdk_path("relative/x.drc", str(root)) == "relative/x.drc"
    assert tokenise_pdk_path("$PDK_ROOT/x.drc", str(root)) == "$PDK_ROOT/x.drc"
    assert tokenise_pdk_path(None, str(root)) is None
    assert tokenise_pdk_path(str(root / "x.drc"), None) == str(root / "x.drc")
    assert resolve_pdk_root_token("$PDK_ROOT", [str(root)]) == str(root)
    assert resolve_pdk_root_token("$PDK_ROOT/x.drc", []) == "$PDK_ROOT/x.drc"
    assert resolve_pdk_root_token("$PDK_ROOT/x.drc", [str(missing), str(root)]) == str(
        root / "x.drc"
    )
    assert resolve_pdk_root_token("$PDK_ROOT/x.drc", [str(missing)]) == str(
        missing / "x.drc"
    )
    assert resolve_pdk_root_token("/elsewhere/x.drc", [str(root)]) == "/elsewhere/x.drc"

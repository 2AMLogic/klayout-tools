"""``tech_lef`` in the ``klt lef-abstract --format json`` report is the
``$PDK_ROOT/<relative>`` token (issue #9155), so a report from a
repo-relative invocation passes ``klt env-provenance lint-envelope`` as
emitted -- no allowlist, no post-processing -- and does not move with the
PDK's mount point. Split from ``test_lef_abstract.py`` to keep that file
under its size ratchet; the PDK fixture helpers are shared, not duplicated,
as in ``test_lef_abstract_no_layout.py``."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import test_lef_abstract as base
from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import pdk as pdk_module
from klayout_tools.cli import main
from klayout_tools.lef_abstract_no_layout import tech_lef_reference
from klayout_tools.pdk_root_token import expand_pdk_root_token

_make_pdk_install = base._make_pdk_install

_TECH_LEF_RELATIVE = (
    "sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef"
)
_TECH_LEF_TOKEN = f"$PDK_ROOT/{_TECH_LEF_RELATIVE}"

#: ``provenance.pdk.source`` for each way a run can find the install.
_SOURCES = {
    "env": "PDK_ROOT environment variable",
    "flag": "--pdk-root flag",
    "search": "search root: ~/pdks-search",
}


def _digest(path: Path) -> str:
    return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"


def _produce(
    capsys,
    monkeypatch,
    tmp_path: Path,
    pdk_root: Path,
    checkout: Path,
    *,
    via: str = "env",
    layout: bool = True,
    layout_from: Path | None = None,
) -> str:
    """Run ``klt lef-abstract --format json`` from a fresh Git checkout with
    every command-line path repo-relative and the PDK installed outside the
    checkout; return stdout verbatim. ``via`` is how the run finds the
    install: ``$PDK_ROOT``, the ``--pdk-root`` flag, or the store search.
    ``layout_from`` copies in a layout written earlier instead of writing a
    fresh one."""
    _isolate_pdk(monkeypatch, tmp_path)
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    monkeypatch.chdir(checkout)
    base._write_socket(base._basic_descriptor(), checkout / "socket.json")
    source = ["--no-layout"]
    if layout:
        if layout_from is None:
            base._write_layout(base._basic_layout(), checkout / "block.gds")
        else:
            shutil.copyfile(layout_from, checkout / "block.gds")
        source = ["block.gds"]
    pdk_flags: list[str] = []
    if via == "env":
        monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    elif via == "flag":
        pdk_flags = ["--pdk-root", str(pdk_root)]
    else:
        monkeypatch.setattr(pdk_module, "STORE_DIRS", ["~/pdks-search"])
    exit_code = main(
        [
            "lef-abstract",
            *source,
            "--socket",
            "socket.json",
            "--macro-name",
            "analog_block",
            "--cell-library",
            "sky130_fd_sc_hd",
            "-o",
            "analog_block.lef",
            *pdk_flags,
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    return captured.out


def _assert_lint_clean(capsys, stdout: str) -> None:
    """Save the producer's stdout verbatim and pass it to the lint CLI."""
    Path("report.json").write_text(stdout, encoding="utf-8")
    exit_code = main(
        ["env-provenance", "lint-envelope", "--format", "json", "report.json"]
    )
    lint = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert lint["status"] == "clean"
    assert lint["finding_count"] == 0
    assert lint["files"] == [{"file": "report.json", "findings": []}]


def _assert_names_the_fixture_tech_lef(report: dict, pdk_root: Path) -> None:
    """The token names the fixture's tech LEF, and ``provenance.deck`` hashes
    the bytes a reader gets by expanding it against the run's own root."""
    assert report["tech_lef"] == _TECH_LEF_TOKEN
    expanded = Path(expand_pdk_root_token(report["tech_lef"], str(pdk_root)))
    assert expanded.read_text(encoding="utf-8") == base._TECH_LEF_TEXT
    assert report["provenance"]["deck"]["content_hash"] == _digest(expanded)


def test_repo_relative_report_passes_lint_envelope(tmp_path, monkeypatch, capsys):
    """Issue #9155: the report as emitted from a repo-relative invocation,
    with the PDK outside the checkout, is committable without editing."""
    pdk_root = tmp_path / "pdk"
    _make_pdk_install(pdk_root, "sky130A")
    stdout = _produce(capsys, monkeypatch, tmp_path, pdk_root, tmp_path / "checkout")

    assert Path("analog_block.lef").is_file()
    report = json.loads(stdout)
    assert report["self_check"]["status"] == "pass"
    assert report["file"] == {"path": "block.gds", "scope": "repo"}
    _assert_names_the_fixture_tech_lef(report, pdk_root)
    _assert_lint_clean(capsys, stdout)


@pytest.mark.parametrize("via", ["env", "flag", "search"])
def test_relocated_install_reports_the_same_reference(
    tmp_path, monkeypatch, capsys, via
):
    """Moving the install to another mount changes neither the reference nor
    the deck hash, however the run found the install -- also through
    ``find_pdk``'s root when ``$PDK_ROOT`` is unset."""
    reports = []
    # One layout for both runs: a GDSII stream carries its write time, so two
    # writes would give ``provenance.input`` two different hashes.
    gds = tmp_path / "block.gds"
    base._write_layout(base._basic_layout(), gds)
    for mount in ("mnt/first", "mnt/second/deeper"):
        # ``_isolate_pdk`` homes each run at ``<area>/home``, which is where
        # the store search looks.
        area = tmp_path / mount
        pdk_root = area / ("home/pdks-search" if via == "search" else "pdk")
        _make_pdk_install(pdk_root, "sky130A")
        stdout = _produce(
            capsys,
            monkeypatch,
            area,
            pdk_root,
            area / "checkout",
            via=via,
            layout_from=gds,
        )
        _assert_names_the_fixture_tech_lef(json.loads(stdout), pdk_root)
        _assert_lint_clean(capsys, stdout)
        reports.append(json.loads(stdout))
    assert reports[0] == reports[1]
    assert reports[0]["provenance"]["pdk"]["source"] == _SOURCES[via]


@pytest.mark.parametrize("link", ["variant", "tech_lef"])
def test_link_into_a_store_outside_the_root_keeps_the_in_root_alias(
    tmp_path, monkeypatch, capsys, link
):
    """A PDK manager's enabled variant link, or a per-file store link: the
    file the run read lives outside the root, and its real path would be an
    absolute host path again. The token keeps the in-root spelling, which
    still expands to the bytes that were read."""
    pdk_root = tmp_path / "pdk"
    real = tmp_path / "store" / _TECH_LEF_RELATIVE
    if link == "variant":
        _make_pdk_install(tmp_path / "store", "sky130A")
        pdk_root.mkdir()
        (pdk_root / "sky130A").symlink_to(
            tmp_path / "store" / "sky130A", target_is_directory=True
        )
    else:
        _make_pdk_install(pdk_root, "sky130A")
        real.parent.mkdir(parents=True)
        (pdk_root / _TECH_LEF_RELATIVE).rename(real)
        (pdk_root / _TECH_LEF_RELATIVE).symlink_to(real)
    assert not real.resolve().is_relative_to(pdk_root.resolve())

    stdout = _produce(capsys, monkeypatch, tmp_path, pdk_root, tmp_path / "checkout")
    report = json.loads(stdout)
    _assert_names_the_fixture_tech_lef(report, pdk_root)
    _assert_lint_clean(capsys, stdout)


def test_link_inside_the_root_names_the_real_tree(tmp_path, monkeypatch, capsys):
    """A manager layout whose version tree sits inside the root tokenises
    through the real tree, as ``klt drc``'s deck token does (#8493). The
    in-root spelling is kept only for a link that leaves the root."""
    versions = tmp_path / "pdk" / "ciel/sky130mcu/versions/abc"
    _make_pdk_install(versions, "sky130A")
    pdk_root = tmp_path / "pdk"
    (pdk_root / "sky130A").symlink_to(
        os.path.relpath(versions / "sky130A", pdk_root), target_is_directory=True
    )
    stdout = _produce(capsys, monkeypatch, tmp_path, pdk_root, tmp_path / "checkout")

    report = json.loads(stdout)
    assert report["tech_lef"] == (
        "$PDK_ROOT/ciel/sky130mcu/versions/abc/sky130A/"
        "libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef"
    )
    expanded = Path(expand_pdk_root_token(report["tech_lef"], str(pdk_root)))
    assert report["provenance"]["deck"]["content_hash"] == _digest(expanded)
    _assert_lint_clean(capsys, stdout)


def test_no_layout_report_carries_the_same_reference(tmp_path, monkeypatch, capsys):
    """Layout-free runs assemble the same report."""
    pdk_root = tmp_path / "pdk"
    _make_pdk_install(pdk_root, "sky130A")
    stdout = _produce(
        capsys, monkeypatch, tmp_path, pdk_root, tmp_path / "checkout", layout=False
    )

    report = json.loads(stdout)
    assert report["file"] == {"path": None, "scope": "absent"}
    _assert_names_the_fixture_tech_lef(report, pdk_root)
    _assert_lint_clean(capsys, stdout)


@pytest.mark.parametrize(
    ("tech_lef", "root", "expected"),
    [
        (
            "/pdk/sky130A/libs.ref/lib/techlef/lib__nom.tlef",
            "/pdk",
            "$PDK_ROOT/sky130A/libs.ref/lib/techlef/lib__nom.tlef",
        ),
        ("/pdk-sky130A/lib__nom.tlef", "/pdk", "/pdk-sky130A/lib__nom.tlef"),
        ("/elsewhere/lib__nom.tlef", "/pdk", "/elsewhere/lib__nom.tlef"),
        ("libs.ref/lib__nom.tlef", "/pdk", "libs.ref/lib__nom.tlef"),
        ("/pdk/sky130A/lib__nom.tlef", None, "/pdk/sky130A/lib__nom.tlef"),
        ("$PDK_ROOT/lib__nom.tlef", "/pdk", "$PDK_ROOT/lib__nom.tlef"),
    ],
)
def test_tech_lef_reference(tech_lef, root, expected):
    """Inside the resolved root the value is the token. Outside the root,
    relative, already a token, or with no root at all, it is reported as
    given -- the convention of ``tokenise_pdk_path``, not a guess."""
    assert tech_lef_reference(tech_lef, {"root": root}) == expected

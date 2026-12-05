"""The ``klt drc --portable-paths`` rewrite as a pure function (issue #8986).

``klayout_tools.drc_portable.portable_report`` over hand-built reports: which
leaves stay strings, which become the ``{path, scope}`` envelope, and that
what the command emits keeps validating against
``docs/schemas/drc-response.schema.json``. The command-level behaviour lives
in ``tests/test_drc_portable_paths.py``.
"""

from __future__ import annotations

import shutil

import pytest

from helpers.drc_portable_fixtures import (
    PACKAGED_DECK,
    PACKAGED_REFERENCE,
    drc_argv,
    mkdir,
    run_json,
    scripted_klayout_exe,
    setup,
    write_deck,
    write_gds,
)
from klayout_tools import drc_portable
from klayout_tools import env_provenance as ep
from test_drc import _drc_response_validator
from test_drc_klayout_engine import _EDGE_PAIR_RDB, _stub_klayout_drc_subprocess

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def tmp_path(tmp_path):
    """Seed a ``.git`` marker so ``tmp_path`` is the run's repo root (the
    ``tests/test_drc.py`` convention)."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    return tmp_path


# --------------------------------------------------------------------------- #
# The string leaves
# --------------------------------------------------------------------------- #


def test_deck_path_forms(tmp_path):
    repo = tmp_path / "repo"
    inside = write_deck(repo / "decks" / "rules.drc")
    outside = write_deck(tmp_path / "elsewhere" / "vendor.lydrc")
    token = "$PDK_ROOT/sky130A/libs.tech/sky130A.lydrc"
    forms = drc_portable.portable_path_string

    assert forms(inside, repo_root=str(repo)) == "decks/rules.drc"
    assert forms(outside, repo_root=str(repo)) == "vendor.lydrc"
    assert forms(inside, repo_root=None) == "rules.drc"
    assert forms("decks/rules.drc", repo_root=str(repo)) == "decks/rules.drc"
    assert forms(token, repo_root=str(repo)) == token
    in_pdk = forms(
        token.replace("$PDK_ROOT", "/opt/pdk"), repo_root=None, pdk_root="/opt/pdk"
    )
    assert in_pdk == token
    outside_pdk = forms(outside, repo_root=None, pdk_root="/opt/pdk")
    assert outside_pdk == "vendor.lydrc"
    assert forms(PACKAGED_DECK, repo_root=str(repo)) == PACKAGED_REFERENCE


def test_packaged_deck_reference_follows_the_real_install(tmp_path):
    """A copy elsewhere is not the package; a symlink to it still is."""
    copy = tmp_path / "site-packages" / "klayout_tools" / "decks" / "asap7.drc"
    copy.parent.mkdir(parents=True)
    shutil.copyfile(PACKAGED_DECK, copy)
    link = tmp_path / "linked.drc"
    link.symlink_to(PACKAGED_DECK)

    assert drc_portable.packaged_deck_reference(str(copy)) is None
    assert drc_portable.packaged_deck_reference(PACKAGED_DECK) == PACKAGED_REFERENCE
    assert drc_portable.packaged_deck_reference(str(link)) == PACKAGED_REFERENCE


def test_portable_report_walks_nested_sides_and_marks_itself(tmp_path):
    """An ``--engine both`` envelope: its own ``file`` is a plain string the
    schema types ``string``, so it stays one; each embedded report's ``file``
    is already the ``{path, scope}`` envelope and is left alone."""
    design = mkdir(tmp_path / "design")
    kept = mkdir(tmp_path / "kept")
    report = {
        "mode": "crosscheck",
        "file": str(design / "top.gds"),
        "deck": "/opt/decks/vendor.drc",
        "native_deck": {
            "deck_file": "/opt/pdk/sky130A/x.lydrc",
            "kind": "pdk_main_script",
        },
        "reports": {
            "curated": {
                "deck": "sky130",
                "file": {"path": "design/top.gds", "scope": "repo"},
            },
            "native": {
                "environment": {
                    "klayout_binary": "/usr/bin/klayout",
                    "klayout_binary_sha256": "ab",
                },
                "deck_artifacts": {"dir": str(kept), "files": {}},
                "negative_control": {"file": str(design / "bad.gds")},
            },
        },
        "warnings": ["wrote /tmp/run-3/top.lyrdb"],
    }

    rewritten = drc_portable.portable_report(
        report, input_path=str(design / "top.gds"), pdk_root="/opt/pdk"
    )

    assert rewritten["file"] == "design/top.gds"
    assert rewritten["deck"] == "vendor.drc"
    assert rewritten["native_deck"]["deck_file"] == "$PDK_ROOT/sky130A/x.lydrc"
    assert rewritten["native_deck"]["kind"] == "pdk_main_script"
    assert rewritten["reports"]["curated"] == report["reports"]["curated"]
    native = rewritten["reports"]["native"]
    assert native["environment"] == {
        "klayout_binary": "klayout",
        "klayout_binary_sha256": "ab",
    }
    assert native["deck_artifacts"] == {"dir": "kept", "files": {}}
    assert native["negative_control"]["file"] == {
        "path": "design/bad.gds",
        "scope": "repo",
    }
    assert rewritten["warnings"] == ["wrote <external>"]
    assert rewritten["portable_paths"] is True
    assert "portable_paths" not in report
    assert ep.find_absolute_path_fields(rewritten) == []


def test_a_relative_string_leaf_outside_the_repository_is_its_basename(tmp_path):
    report = {"deck": "/elsewhere/vendor.drc", "deck_artifacts": {"dir": "/x/kept"}}
    repo = mkdir(tmp_path / "repo")
    (repo / ".git").mkdir()

    rewritten = drc_portable.portable_report(
        report, input_path=str(repo / "top.gds"), pdk_root=None
    )

    assert rewritten["deck"] == "vendor.drc"
    assert rewritten["deck_artifacts"] == {"dir": "kept"}


# --------------------------------------------------------------------------- #
# Schema conformance: a portable report is still a `drc-response`
# --------------------------------------------------------------------------- #


def _schema_errors(report):
    return [
        f"{'.'.join(str(part) for part in error.path)}: {error.message[:120]}"
        for error in _drc_response_validator().iter_errors(report)
    ]


def test_a_portable_report_validates_against_the_response_schema(tmp_path, capsys):
    """Every optional path-bearing block at once, each given a host path the
    rewrite has to carry off without changing a field's documented type."""
    layout, deck, _ = setup(tmp_path)
    control = write_gds(tmp_path / "bad.gds")
    exe = scripted_klayout_exe(tmp_path / "pinned" / "klayout", _EDGE_PAIR_RDB)
    artifacts = mkdir(tmp_path / "evidence" / "native")

    code, report = run_json(
        capsys,
        drc_argv(
            layout,
            deck,
            exe,
            "--portable-paths",
            "--negative-control",
            control,
            "--keep-deck-artifacts",
            str(artifacts),
        ),
    )

    assert code == 3
    assert report["portable_paths"] is True
    assert report["deck"] == "decks/rules.drc"
    assert report["deck_artifacts"]["dir"] == "evidence/native"
    assert report["negative_control"]["file"] == {"path": "bad.gds", "scope": "repo"}
    assert ep.find_absolute_path_fields(report) == []
    assert _schema_errors(report) == []


def test_a_portable_crosscheck_envelope_validates_against_the_response_schema(
    tmp_path, monkeypatch, capsys
):
    layout, deck, exe = setup(tmp_path)
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EDGE_PAIR_RDB)

    _, report = run_json(
        capsys,
        [
            "drc",
            layout,
            "--engine",
            "both",
            "--deck",
            "sky130",
            "--deck-file",
            deck,
            "--klayout-binary",
            exe,
            "--portable-paths",
        ],
    )

    assert isinstance(report["file"], str)
    assert _schema_errors(report) == []


def test_a_portable_curated_report_validates_against_the_response_schema(
    tmp_path, capsys
):
    layout, _, _ = setup(tmp_path)

    _, report = run_json(
        capsys, ["drc", layout, "--deck", "sky130", "--portable-paths"]
    )

    assert report["portable_paths"] is True
    assert _schema_errors(report) == []

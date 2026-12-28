"""``klt drc --portable-paths`` / ``request.portable_paths`` (issue #8986).

A default ``--engine klayout`` report records ``deck`` (a packaged deck's
install path) and ``environment.klayout_binary`` as absolute host paths, so
a committed envelope fails ``klt env-provenance lint-envelope`` as emitted.
The opt-in rewrites the returned report only -- ``klt lvs``'s
``portable_paths`` contract (#3798) -- and leaves the default report
unchanged. ``--check`` / ``--check --rerun`` of a portable report live in
``tests/test_drc_portable_paths_check.py``, the rewrite as a pure function in
``tests/test_drc_portable_paths_rewrite.py``.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from helpers.drc_portable_fixtures import (
    PACKAGED_DECK,
    PACKAGED_REFERENCE,
    REPO_ROOT,
    drc_argv,
    lint,
    mkdir,
    request,
    run,
    run_json,
    setup,
    write_deck,
    write_gds,
)
from klayout_tools import _provenance, drc_batch, place_and_route_request
from klayout_tools import env_provenance as ep
from klayout_tools.cli._drc_batch_cmd import to_request
from klayout_tools.cli.drc_cmd import _REQUEST_FIELD_DESTS
from klayout_tools.cli.parser import create_parser
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.lvs_run_options import _validate_portable_paths
from test_drc_klayout_engine import (
    _EDGE_PAIR_RDB,
    _stub_klayout_drc_subprocess,
    _stub_versioned_klayout,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

PINNED_KLT_VERSION = "0.0.0+test"


@pytest.fixture(autouse=True)
def _pinned_build_identity(monkeypatch):
    """Every report in this module carries the same build identity (issue #9218).

    An editable install recomputes ``provenance.klt_version`` and the
    ``klt_build_handle`` pair from ``git status`` on every report it builds,
    so a tracked file edited anywhere in the checkout mid-test flips
    ``.dirty`` on (and the reinstall spec off) between two reports a test
    asserts equal. Pin both, as ``tests/test_provenance.py`` does."""
    monkeypatch.setattr(
        _provenance.build_identity, "build_version", lambda: PINNED_KLT_VERSION
    )
    monkeypatch.setattr(_provenance, "klt_build_handle", lambda: (None, None))


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so ``tmp_path`` is the run's repo root (the
    ``tests/test_drc.py`` convention): the layout, the deck and the binary
    then sit in the realistic position of a design inside a repo."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    return tmp_path


# --------------------------------------------------------------------------- #
# Request field and flag
# --------------------------------------------------------------------------- #


def test_flag_is_reachable_from_a_request_document():
    args = create_parser().parse_args(["drc", "x.gds", "--portable-paths"])

    assert args.portable_paths is True
    assert _REQUEST_FIELD_DESTS["portable_paths"] == "portable_paths"
    assert "portable_paths" in args.request_argv_flags


@pytest.mark.parametrize("value", ["yes", 1, [True]])
def test_non_boolean_request_field_is_a_clean_error(
    tmp_path, monkeypatch, capsys, value
):
    """Refused before the binary is probed or launched."""
    monkeypatch.delenv("KLT_KLAYOUT_BINARY", raising=False)
    calls = _stub_versioned_klayout(monkeypatch)
    layout, deck, _ = setup(tmp_path)
    doc = request(
        tmp_path, file=layout, engine="klayout", deck_file=deck, portable_paths=value
    )

    code, printed = run(capsys, ["drc", doc])

    assert code == 1
    assert "request field 'portable_paths' must be a boolean" in printed
    assert calls == []


def test_request_document_and_flag_are_mutually_exclusive(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.delenv("KLT_KLAYOUT_BINARY", raising=False)
    _stub_versioned_klayout(monkeypatch)
    layout, deck, _ = setup(tmp_path)
    doc = request(tmp_path, file=layout, engine="klayout", deck_file=deck)

    code, printed = run(capsys, ["drc", doc, "--portable-paths"])

    assert code == 1
    assert "--portable-paths was also given" in printed


@pytest.mark.parametrize(
    "mode",
    [
        ["--list-rules", "--deck", "sky130"],
        ["--engine", "klayout", "--list-rule-categories"],
    ],
)
def test_listing_modes_reject_the_flag(capsys, mode):
    """A listing is no run report; the flag is refused, never ignored."""

    code, printed = run(capsys, ["drc", *mode, "--portable-paths"])

    assert code == 1
    assert "also given: --portable-paths" in printed


def test_check_rejects_the_flag(capsys):
    code, printed = run(capsys, ["drc", "--check", "missing.json", "--portable-paths"])

    assert code == 1
    assert "--portable-paths cannot be combined with --check" in printed


# --------------------------------------------------------------------------- #
# The rewrite
# --------------------------------------------------------------------------- #


def test_flag_and_request_field_produce_the_same_report(tmp_path, monkeypatch, capsys):
    layout, deck, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)
    doc = request(
        tmp_path,
        file=layout,
        engine="klayout",
        deck_file=deck,
        klayout_binary=exe,
        portable_paths=True,
    )

    code, from_flag = run_json(capsys, drc_argv(layout, deck, exe, "--portable-paths"))
    code_doc, from_request = run_json(capsys, ["drc", doc])

    assert code == code_doc == 4
    assert from_request == from_flag


@pytest.mark.parametrize("field", [None, False])
def test_default_report_is_unchanged(tmp_path, monkeypatch, capsys, field):
    """Absent or ``false``: no new key, no changed value -- the CLI report
    equals the engine's own, key for key."""
    monkeypatch.delenv("KLT_KLAYOUT_BINARY", raising=False)
    layout, deck, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)
    fields = {
        "file": layout,
        "engine": "klayout",
        "deck_file": deck,
        "klayout_binary": exe,
    }
    if field is not None:
        fields["portable_paths"] = field

    code, argv_report = run_json(capsys, drc_argv(layout, deck, exe))
    code_doc, request_report = run_json(capsys, ["drc", request(tmp_path, **fields)])
    engine_report = run_drc_klayout_engine(layout, deck, klayout_binary=exe)

    assert code == code_doc == 4
    assert argv_report == request_report == engine_report
    for report in (argv_report, request_report, engine_report):
        assert report["provenance"]["klt_version"] == PINNED_KLT_VERSION
    assert "portable_paths" not in argv_report
    assert argv_report["deck"] == deck
    assert argv_report["environment"]["klayout_binary"] == exe


def test_packaged_deck_and_binary_lint_clean_with_an_empty_allow_list(
    tmp_path, monkeypatch, capsys
):
    """The issue's case: a packaged deck and a PATH-resolved binary, both
    recorded as host paths by default, in a report that now lints clean."""
    layout, _, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)
    out = tmp_path / "drc.json"

    code, report = run_json(
        capsys, drc_argv(layout, PACKAGED_DECK, exe, "--portable-paths", "-o", str(out))
    )

    assert code == 4
    assert report["deck"] == PACKAGED_REFERENCE
    assert report["environment"]["klayout_binary"] == "klayout"
    assert report["portable_paths"] is True
    assert ep.find_absolute_path_fields(report) == []
    assert lint(capsys, str(out)) == (
        0,
        {
            "schema_version": 1,
            "status": "clean",
            "finding_count": 0,
            "recommendation": ep.ENVELOPE_LINT_RECOMMENDATION,
            "files": [{"file": str(out), "findings": []}],
        },
    )


def test_pdk_root_deck_lints_clean(tmp_path, monkeypatch, capsys):
    """A deck inside the resolved PDK root is the engine's own ``$PDK_ROOT/``
    token already; the rewrite leaves it and still cleans the binary."""
    deck = write_deck(
        mkdir(tmp_path / "pdk_install") / "sky130A" / "libs.tech" / "sky130A.lydrc"
    )
    layout, _, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)
    out = tmp_path / "drc.json"

    code, report = run_json(
        capsys,
        drc_argv(
            layout,
            deck,
            exe,
            "--pdk",
            "sky130A",
            "--pdk-root",
            str(tmp_path / "pdk_install"),
            "--portable-paths",
            "-o",
            str(out),
        ),
    )

    lint_code, lint_report = lint(capsys, str(out))
    assert code == 4
    assert report["deck"].startswith("$PDK_ROOT/")
    assert report["deck"].endswith("sky130A.lydrc")
    assert report["environment"]["klayout_binary"] == "klayout"
    assert ep.find_absolute_path_fields(report) == []
    assert (lint_code, lint_report["status"], lint_report["finding_count"]) == (
        0,
        "clean",
        0,
    )


def test_portable_report_keeps_the_identity_fields(tmp_path, monkeypatch, capsys):
    layout, deck, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)

    _, default = run_json(capsys, drc_argv(layout, deck, exe))
    _, portable = run_json(capsys, drc_argv(layout, deck, exe, "--portable-paths"))

    assert portable["provenance"] == default["provenance"]
    assert (
        portable["environment"]["klayout_binary_sha256"]
        == default["environment"]["klayout_binary_sha256"]
    )
    assert {key for key in default if default[key] != portable[key]} == {
        "deck",
        "environment",
    }
    assert set(portable) == set(default) | {"portable_paths"}


def test_portable_reports_of_one_design_agree_across_checkouts(
    tmp_path, monkeypatch, capsys
):
    """The property the flag exists for: one design checked out at two
    absolute locations yields a single portable report, where the default
    reports differ in exactly the two host-path fields."""
    design = tmp_path / "template"
    layout, deck, exe = setup(design)
    (design / ".git").mkdir()
    _stub_versioned_klayout(monkeypatch)
    plain, rewritten = [], []

    for name in ("checkout-a", "checkout-b"):
        root = tmp_path / name
        shutil.copytree(design, root)
        here = [path.replace(str(design), str(root), 1) for path in (layout, deck, exe)]
        _, default = run_json(capsys, drc_argv(*here))
        _, portable = run_json(capsys, drc_argv(*here, "--portable-paths"))
        plain.append(default)
        rewritten.append(portable)

    first, second = plain
    assert {key for key in first if first[key] != second[key]} == {
        "deck",
        "environment",
    }
    assert rewritten[0] == rewritten[1]
    assert rewritten[0]["deck"] == "decks/rules.drc"
    assert rewritten[0]["file"] == {"path": "top.gds", "scope": "repo"}
    assert ep.find_absolute_path_fields(rewritten[0]) == []


def test_bare_name_binary_is_already_portable(tmp_path, monkeypatch, capsys):
    """``klayout`` with nothing on ``PATH``: unchanged, and not a finding."""
    layout, deck, _ = setup(tmp_path)
    monkeypatch.delenv("KLT_KLAYOUT_BINARY", raising=False)
    which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name: None if name == "klayout" else which(name)
    )
    _stub_versioned_klayout(monkeypatch)
    argv = ["drc", layout, "--engine", "klayout", "--deck-file", deck]

    _, default = run_json(capsys, argv)
    _, portable = run_json(capsys, [*argv, "--portable-paths"])

    environment = {"klayout_binary": "klayout", "klayout_binary_sha256": None}
    assert default["environment"] == portable["environment"] == environment


def test_engine_both_rewrites_the_native_side(tmp_path, monkeypatch, capsys):
    """The envelope's own ``file`` is a plain string the schema types
    ``string``, so it becomes a portable string; each embedded report's
    ``file`` is already the ``{path, scope}`` envelope and is left alone."""
    layout, deck, exe = setup(tmp_path)
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EDGE_PAIR_RDB)

    code, report = run_json(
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

    native = report["reports"]["native"]
    assert code == 3
    assert report["portable_paths"] is True
    assert report["file"] == "top.gds"
    assert native["deck"] == "decks/rules.drc"
    assert native["file"] == {"path": "top.gds", "scope": "repo"}
    assert report["reports"]["curated"]["file"] == native["file"]
    assert native["environment"]["klayout_binary"] == "klayout"
    assert report["reports"]["curated"]["deck"] == "sky130"
    assert ep.find_absolute_path_fields(report) == []


@pytest.mark.parametrize("inside_repo", [True, False])
def test_negative_control_becomes_an_envelope(
    tmp_path, monkeypatch, capsys, inside_repo
):
    """The control is an input: it gets ``file``'s own ``{path, scope}``
    shape -- repo-relative inside the repo, no path at all outside it."""
    if inside_repo:
        control = write_gds(tmp_path / "bad.gds")
    else:  # a sibling of the repo: outside every repository
        control = write_gds(tmp_path.parent / f"{tmp_path.name}-external" / "bad.gds")
    layout, deck, exe = setup(tmp_path)
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EDGE_PAIR_RDB)
    out = tmp_path / "drc.json"

    code, report = run_json(
        capsys,
        drc_argv(
            layout,
            deck,
            exe,
            "--portable-paths",
            "--negative-control",
            control,
            "-o",
            str(out),
        ),
    )

    assert code == 3
    expected = (
        {"path": "bad.gds", "scope": "repo"}
        if inside_repo
        else {"path": None, "scope": "external"}
    )
    assert report["negative_control"]["file"] == expected
    assert ep.find_absolute_path_fields(report) == []


def test_deck_var_values_are_echoed_verbatim(tmp_path, monkeypatch, capsys):
    """``provenance.deck.options`` is an *input* echo that ``--check --rerun``
    replays byte for byte, so the rewrite leaves it alone: a deck var that
    carries a host path stays a lint finding the consumer must fix at the
    request, never a silently altered deck global."""
    layout, deck, exe = setup(tmp_path)
    host_dir = str(tmp_path / "scratch" / "out")
    _stub_versioned_klayout(monkeypatch)

    _, report = run_json(
        capsys,
        drc_argv(
            layout, deck, exe, "--portable-paths", "--deck-var", f"out_dir={host_dir}"
        ),
    )

    assert report["provenance"]["deck"]["options"] == {"out_dir": host_dir}
    assert [finding["field"] for finding in ep.find_absolute_path_fields(report)] == [
        "provenance.deck.options.out_dir"
    ]


# --------------------------------------------------------------------------- #
# Batch backend and the linter's pointer
# --------------------------------------------------------------------------- #


def test_batch_request_names_the_field_but_never_sends_it():
    """``--backend batch`` keeps the field in the caller's request body like
    every other field (it names no host path, so it is never refused), but as
    a caller-side field ``package`` drops it from the runner's request: the
    rewrite is applied here, not on the runner (issue #9007)."""
    args = create_parser().parse_args(
        ["drc", "top.gds", "--pdk", "sky130A", "--portable-paths"]
    )

    assert to_request(args, _REQUEST_FIELD_DESTS)["portable_paths"] is True
    plain = create_parser().parse_args(["drc", "top.gds", "--pdk", "sky130A"])
    assert "portable_paths" not in to_request(plain, _REQUEST_FIELD_DESTS)
    assert "portable_paths" not in drc_batch.REFUSED_PATH_FIELDS
    assert "portable_paths" in drc_batch.CALLER_SIDE_FIELDS


def test_lint_recommendation_names_only_verbs_that_accept_the_field():
    text = ep.ENVELOPE_LINT_RECOMMENDATION

    assert set(re.findall(r"klt ([a-z-]+)", text)) == {"lvs", "drc", "place-and-route"}
    assert "portable_paths" in _REQUEST_FIELD_DESTS
    assert _validate_portable_paths(True) is True
    assert place_and_route_request._validate_portable_paths(True) is True
    assert text.index("portable_paths") < text.index("--allow-prefix")


def test_docs_document_the_field():
    docs = REPO_ROOT / "docs"
    drc_doc = (docs / "cli" / "drc.md").read_text(encoding="utf-8")
    env_doc = (docs / "cli" / "env-provenance.md").read_text(encoding="utf-8")

    assert "| `portable_paths` | boolean | `--portable-paths` |" in drc_doc
    assert drc_doc.count("--portable-paths") >= 3
    assert re.search(
        r"`klt lvs`,\s*`klt drc` and\s*`klt place-and-route` accept", env_doc
    )
    assert "`klt drc`" in env_doc
    assert "--portable-paths" in env_doc

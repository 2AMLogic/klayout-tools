"""`klt erc --check` resolves an explicit layout against the cwd (issue
#12520). By default, it resolves its two echoed inputs against two different
roots (issue #10218): the `spec` string against the cwd, the repo-scoped
`file` against the checkout containing the report. A report fetched out of
its checkout therefore reads `status: drifted` -- and before #10218 the
`file` line said nothing about why, while the `spec` line's hint was `null`.

The five-key diagnostic block's own pins live in
`tests/test_report_verify_hints.py`, the shared helper's file.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from klayout_tools._provenance import content_hash
from klayout_tools.cli import main
from klayout_tools.erc import check_erc_report
from test_erc import _basic_fixture, _basic_spec, _committed_erc_report

_INPUT = "provenance.input.content_hash"
_SPEC = "provenance.spec.content_hash"


def _erc_report(directory, *, file_value, spec_value, input_hash, spec_hash):
    doc = {
        "file": file_value,
        "spec": spec_value,
        "provenance": {
            "input": {"content_hash": input_hash},
            "spec": {"content_hash": spec_hash},
        },
    }
    path = directory / "erc-report.json"
    path.write_text(json.dumps(doc))
    return str(path)


def _check(result, field):
    return next(c for c in result["checks"] if c["field"] == field)


@pytest.mark.skipif(shutil.which("git") is None, reason="requires git check-ignore")
@pytest.mark.parametrize(
    ("changed", "status", "code"), [(False, "match", 0), (True, "drifted", 3)]
)
def test_erc_check_ignored_layout(tmp_path, monkeypatch, capsys, changed, status, code):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    (tmp_path / ".gitignore").write_text("ignored/\n")
    layout = tmp_path / "ignored/basic.gds"
    layout.parent.mkdir()
    _basic_fixture(layout)
    _basic_spec(tmp_path / "spec.json")
    report = tmp_path / "erc.json"
    assert main(["erc", "ignored/basic.gds", "spec.json", "-o", report.name]) == 3
    capsys.readouterr()
    saved = report.read_bytes()
    assert json.loads(saved)["file"] == {"path": None, "scope": "external"}
    assert b"ignored/basic.gds" not in saved
    assert main(["erc", "--check", report.name, "--format", "json"]) == 3
    assert _check(json.loads(capsys.readouterr().out), _INPUT)["actual"] is None
    expected = "sha256:" + hashlib.sha256(layout.read_bytes()).hexdigest()
    if changed:
        layout.write_bytes(b"different bytes")

    args = ["erc", "--check", report.name, "--layout", "ignored/basic.gds"]
    assert main([*args, "--format", "json"]) == code
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == status
    assert _check(result, _INPUT) == {
        "field": _INPUT,
        "expected": expected,
        "actual": "sha256:" + hashlib.sha256(layout.read_bytes()).hexdigest(),
        "match": not changed,
    }
    assert _check(result, _SPEC)["match"] is True
    assert main(args) == code
    assert f"status: {status}" in capsys.readouterr().out
    assert report.read_bytes() == saved


@pytest.mark.parametrize("field", ["input", "spec", "deck"])
def test_erc_check_layout_still_requires_every_hash(tmp_path, capsys, field):
    layout, spec, report = _committed_erc_report(tmp_path, deck="sky130")
    doc = json.loads(report.read_bytes())
    if field == "input":
        del doc["provenance"]["input"]["content_hash"]
    elif field == "spec":
        spec.write_text(spec.read_text() + "\n")
    else:
        doc["provenance"]["deck"]["content_hash"] = "sha256:" + "0" * 64
    report.write_text(json.dumps(doc))

    args = ["erc", "--check", str(report), "--layout", str(layout), "--format", "json"]
    assert main(args) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert [c["field"] for c in result["checks"] if not c["match"]] == [
        f"provenance.{field}.content_hash"
    ]


@pytest.mark.parametrize(
    "mode", [["layout.gds", "spec.json"], ["--check", "r", "--rerun"]]
)
def test_erc_layout_requires_cheap_check(mode, capsys):
    assert main(["erc", *mode, "--layout", "other.gds"]) == 1
    assert "--layout requires --check" in capsys.readouterr().err


@pytest.fixture
def moved_erc_report(tmp_path):
    """A checkout holding the layout, an ERC report committed beside its spec
    (the spec echoed relative, so it resolves only from the report's own
    directory), and an unchanged copy of that report outside every checkout
    -- an evidence store or a review scratch directory. ``inside``/``outside``
    are the two report paths; ``reports``/``elsewhere`` the two cwds."""
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / "basic.gds").write_bytes(b"gds-bytes")
    reports = checkout / "reports"
    reports.mkdir()
    spec = reports / "basic.erc.json"
    spec.write_text("{}")
    inside = _erc_report(
        reports,
        file_value={"path": "basic.gds", "scope": "repo"},
        spec_value="basic.erc.json",
        input_hash=content_hash(str(checkout / "basic.gds")),
        spec_hash=content_hash(str(spec)),
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    outside = str(scratch / "erc-report.json")
    shutil.copy(inside, outside)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    return SimpleNamespace(
        inside=inside,
        outside=outside,
        checkout=checkout,
        scratch=scratch,
        reports=reports,
        elsewhere=elsewhere,
    )


def test_erc_check_empty_override_never_falls_back_to_repo(moved_erc_report, capsys):
    assert main(["erc", "--check", moved_erc_report.inside, "--layout", ""]) == 1
    assert "--layout requires a non-empty path" in capsys.readouterr().err


def test_erc_check_missing_override_never_falls_back_to_repo(
    moved_erc_report, monkeypatch
):
    monkeypatch.chdir(moved_erc_report.reports)
    result = check_erc_report(moved_erc_report.inside, layout_path="missing.gds")
    assert result["status"] == "drifted"
    layout = _check(result, _INPUT)
    assert layout["match"] is False
    assert layout["actual"] is None
    assert layout["input_not_found"]["path"] == "missing.gds"
    assert _check(result, _SPEC)["match"] is True


def test_erc_check_unreadable_override_still_checks_spec(
    moved_erc_report, monkeypatch, capsys
):
    def hash_unless_locked(path):
        if path == "locked.gds":
            raise PermissionError(13, "Permission denied", path)
        return content_hash(path)

    monkeypatch.chdir(moved_erc_report.reports)
    monkeypatch.setattr("klayout_tools.erc.content_hash", hash_unless_locked)
    args = ["erc", "--check", moved_erc_report.inside, "--layout", "locked.gds"]
    assert main([*args, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    layout = _check(result, _INPUT)
    assert layout["actual"] is None and layout["match"] is False
    assert "Permission denied" in layout["error"]
    assert _check(result, _SPEC)["match"] is True


def _two_roots(cwd, checkout):
    return (
        "a plain path resolves against the current working directory "
        f"({cwd}), not the report's directory; a repo-scoped echo "
        '({path, scope: "repo"}) resolves against the checkout containing '
        f"the report ({checkout})"
    )


def _unplaced_file_hint(report_dir):
    return (
        'the recorded path is repo-scoped (scope: "repo") and resolves against '
        "the checkout containing the report, but no git checkout contains the "
        f"report's directory ({report_dir}); run --check on a report kept "
        "inside the checkout"
    )


@pytest.mark.parametrize(
    ("report_at", "cwd_at", "file_line", "spec_line"),
    [
        pytest.param("inside", "reports", "match", "match", id="in/reports"),
        pytest.param("inside", "elsewhere", "match", "beside", id="in/elsewhere"),
        pytest.param("outside", "reports", "unplaced", "match", id="out/reports"),
        pytest.param("outside", "elsewhere", "unplaced", "cwd", id="out/elsewhere"),
    ],
)
def test_erc_check_moved_report_matrix_explains_every_null_actual(
    moved_erc_report, monkeypatch, report_at, cwd_at, file_line, spec_line
):
    """The issue's four report/cwd combinations: a line that re-hashes to
    ``null`` always says why; a line that resolves never does."""
    cwd = getattr(moved_erc_report, cwd_at)
    monkeypatch.chdir(cwd)

    result = check_erc_report(getattr(moved_erc_report, report_at))

    for field, kind in ((_INPUT, file_line), (_SPEC, spec_line)):
        check = _check(result, field)
        if kind == "match":
            assert check["match"] is True
            assert "input_not_found" not in check
            continue
        assert (check["actual"], check["match"]) == (None, False)
        missing = check["input_not_found"]
        assert missing["hint"] is not None
        if kind == "beside":
            assert missing["found_relative_to_report"] is not None
            assert missing["resolved_against"] == str(cwd)
            # The recovery advice, and both roots.
            assert missing["hint"] == (
                "run --check from the report's directory; request-file-relative "
                f"paths resolve against {moved_erc_report.reports}; "
                + _two_roots(cwd, moved_erc_report.checkout)
            )
        else:
            assert missing["found_relative_to_report"] is None
            assert missing["resolved_against"] == (
                None if kind == "unplaced" else str(cwd)
            )
    assert result["status"] == (
        "match" if (file_line, spec_line) == ("match", "match") else "drifted"
    )


def test_erc_check_repo_scoped_file_outside_every_checkout_pins_the_five_keys(
    moved_erc_report, monkeypatch
):
    """The remaining gap of issue #10218: no checkout contains the report, so
    ``resolve_committed_path`` found no root to join the ``file`` path to and
    nothing was looked for. The line keeps its comparison and gains the block
    from what the report recorded -- no cwd anchor, a hint naming the
    directory no checkout contains -- with ``status`` and the exit code as
    they were."""
    monkeypatch.chdir(moved_erc_report.checkout)
    expected = content_hash(str(moved_erc_report.checkout / "basic.gds"))

    result = check_erc_report(moved_erc_report.outside)

    assert result["status"] == "drifted"
    check = _check(result, _INPUT)
    assert (check["expected"], check["actual"], check["match"]) == (
        expected,
        None,
        False,
    )
    assert check["input_not_found"] == {
        "path": "basic.gds",
        "resolved": "basic.gds",
        "found_relative_to_report": None,
        "resolved_against": None,
        "hint": _unplaced_file_hint(moved_erc_report.scratch),
    }


def test_erc_check_cwd_anchored_spec_names_the_cwd_and_the_other_root(
    moved_erc_report, monkeypatch
):
    """A relative ``spec`` missing at the cwd with no copy beside the report
    never carries a ``null`` hint: it names the cwd the spec resolved against
    and the checkout a repo-scoped ``file`` resolves against."""
    monkeypatch.chdir(moved_erc_report.elsewhere)

    result = check_erc_report(moved_erc_report.outside)

    assert result["status"] == "drifted"
    check = _check(result, _SPEC)
    assert (check["actual"], check["match"]) == (None, False)
    assert check["input_not_found"] == {
        "path": "basic.erc.json",
        "resolved": str(moved_erc_report.elsewhere / "basic.erc.json"),
        "found_relative_to_report": None,
        "resolved_against": str(moved_erc_report.elsewhere),
        "hint": (
            "a plain path resolves against the current working directory "
            f"({moved_erc_report.elsewhere}), not the report's directory; "
            'a repo-scoped echo ({path, scope: "repo"}) resolves against the '
            "checkout containing the report, but no git checkout contains "
            f"the report's directory ({moved_erc_report.scratch})"
        ),
    }


def test_erc_check_placed_repo_file_missing_from_its_checkout_has_no_hint(
    moved_erc_report, monkeypatch
):
    """The documented exception to the non-null ``hint``: the report is inside
    its checkout, so the repo-scoped ``file`` is joined to that root and looked
    for as an absolute path. When the recorded file is gone, ``resolved`` names
    what was looked for and there is no remedy or further root to add."""
    gds = moved_erc_report.checkout / "basic.gds"
    gds.rename(moved_erc_report.checkout / "renamed.gds")
    monkeypatch.chdir(moved_erc_report.elsewhere)

    missing = _check(check_erc_report(moved_erc_report.inside), _INPUT)[
        "input_not_found"
    ]

    assert missing == {
        "path": str(gds),
        "resolved": str(gds),
        "found_relative_to_report": None,
        "resolved_against": None,
        "hint": None,
    }


def test_erc_check_missing_spec_names_the_checkout_root_in_text(
    moved_erc_report, monkeypatch, capsys
):
    (moved_erc_report.reports / "basic.erc.json").unlink()
    monkeypatch.chdir(moved_erc_report.elsewhere)

    assert main(["erc", "--check", moved_erc_report.inside, "--format", "text"]) == 3

    out = capsys.readouterr().out
    assert (
        f"note:     {_two_roots(moved_erc_report.elsewhere, moved_erc_report.checkout)}"
        in out
    )


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_erc_check_unplaced_file_keeps_exit_3_and_text_names_the_input(
    moved_erc_report, monkeypatch, capsys, fmt
):
    """Only the additive key changes: the comparison, ``status: drifted`` and
    exit ``3`` are what they were, and ``--format text`` says "input not
    found" for the recorded path, then the hint."""
    monkeypatch.chdir(moved_erc_report.checkout)

    assert main(["erc", "--check", moved_erc_report.outside, "--format", fmt]) == 3
    out = capsys.readouterr().out
    if fmt == "json":
        payload = json.loads(out)
        payload = payload.get("data", payload)
        assert payload["status"] == "drifted"
        assert _check(payload, _INPUT)["input_not_found"]["path"] == "basic.gds"
        return
    assert "status: drifted" in out
    assert "actual:   None (input not found: basic.gds)" in out
    assert f"note:     {_unplaced_file_hint(moved_erc_report.scratch)}" in out


def test_erc_check_unplaced_file_in_a_gzip_report(moved_erc_report):
    """Compression is detected by content, so a ``.gz`` report is diagnosed
    the same way."""
    compressed = moved_erc_report.scratch / "erc-report.json.gz"
    with open(moved_erc_report.outside, "rb") as src:
        with gzip.open(compressed, "wb") as dst:
            shutil.copyfileobj(src, dst)

    missing = _check(check_erc_report(str(compressed)), _INPUT)["input_not_found"]

    assert missing["path"] == "basic.gds"
    assert missing["hint"] == _unplaced_file_hint(moved_erc_report.scratch)


@pytest.mark.parametrize(
    "echo",
    [
        {"path": None, "scope": "external"},
        {"path": None, "scope": "absent"},
        {"scope": "repo"},
        {"path": "", "scope": "repo"},
    ],
    ids=["external", "absent", "repo-no-path", "repo-empty-path"],
)
def test_erc_check_file_echo_naming_no_path_stays_undiagnosed(tmp_path, echo):
    """Nothing was recorded, so there is nothing to locate: such a line, and
    a missing ``spec`` echo, render exactly as before issue #10218."""
    report = _erc_report(
        tmp_path,
        file_value=echo,
        spec_value=None,
        input_hash="sha256:recorded-input",
        spec_hash=None,
    )

    result = check_erc_report(report)

    assert result["status"] == "drifted"
    assert _check(result, _INPUT) == {
        "field": _INPUT,
        "expected": "sha256:recorded-input",
        "actual": None,
        "match": False,
    }
    assert _check(result, _SPEC) == {
        "field": _SPEC,
        "expected": None,
        "actual": None,
        "match": False,
    }

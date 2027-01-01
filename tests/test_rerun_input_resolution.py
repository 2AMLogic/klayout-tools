"""`klt erc`/`klt extract`/`klt lvs --check --rerun` input resolution outside
every git checkout (issue #12427, the #11361 fix `klt drc` already has).

A committed report whose primary input is ``scope: "repo"`` with a path,
copied out of its checkout (an evidence store, a source export, a review
scratch directory), used to exit ``1`` with "committed report has no 'file'
field to rerun" (``klt lvs``: "no 'layout'/'reference' field to rerun") --
false: the field and its path were recorded, and it was the checkout that
was missing. ``--rerun`` now names the recorded path and the missing
checkout. An echo that names no path keeps the old message, and so does a
report inside a checkout whose input file is gone.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import env_provenance
from klayout_tools.cli import main
from klayout_tools.erc import ErcError, rerun_erc_report
from klayout_tools.extract import ExtractError, rerun_extract_report
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from test_drc_rerun_input_resolution import _checkout_root_within
from test_erc import _basic_fixture, _basic_spec

_INV_GDS = Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"

_SPICE = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""

_NO_PATH_ECHOES = [
    pytest.param(None, id="no-field"),
    pytest.param({"path": None, "scope": "external"}, id="external"),
    pytest.param({"path": None, "scope": "absent"}, id="absent"),
    pytest.param({"path": None, "scope": "repo"}, id="repo-null-path"),
    pytest.param({"path": "", "scope": "repo"}, id="repo-empty-path"),
]


def _unplaced(recorded: str, report: Path, field: str | None = None) -> str:
    """The error for a recorded repo-scoped path that no checkout places."""
    what = f"the {field!r} input" if field else "the input"
    return (
        f"cannot resolve {what} {recorded!r} recorded by committed report "
        f'{report}: the recorded path is repo-scoped (scope: "repo") and '
        "resolves against the checkout containing the report, but no git "
        f"checkout contains the report's directory ({report.parent}); run "
        "--rerun on a report kept inside the checkout"
    )


def _assert_cli_error(capsys, command: str, argv: list[str], message: str) -> None:
    """Both formats exit 1 with the cause on stderr and nothing on stdout."""
    capsys.readouterr()
    assert main([command, *argv]) == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", f"klt {command}: {message}\n")
    assert main([command, *argv, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {"command": command, "message": message},
    }


def _set_echo(report_path: Path, field: str, value) -> None:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if value is None:
        del report[field]
    else:
        report[field] = value
    report_path.write_text(json.dumps(report), encoding="utf-8")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A git checkout to record reports in. A repository above ``tmp_path``
    is hidden, so a copy beside the checkout is outside every checkout
    wherever pytest keeps its temporary directories."""
    monkeypatch.setattr(
        env_provenance, "find_repo_root", _checkout_root_within(tmp_path)
    )
    root = tmp_path / "checkout"
    (root / ".git").mkdir(parents=True)
    return root


def _copy_outside(checkout: Path) -> Path:
    """The issue's reproduction: every file copied out of the checkout."""
    copy = checkout.parent / "copy"
    shutil.copytree(checkout, copy, ignore=shutil.ignore_patterns(".git"))
    assert env_provenance.find_repo_root(copy) is None
    return copy


def _erc_report(checkout: Path, monkeypatch, capsys) -> Path:
    """`klt erc basic.gds spec.json --format json > rep.json` in the checkout."""
    _basic_fixture(checkout / "basic.gds")
    _basic_spec(checkout / "spec.json")
    monkeypatch.chdir(checkout)
    main(["erc", "basic.gds", "spec.json", "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    assert report["file"] == {"path": "basic.gds", "scope": "repo"}
    (checkout / "rep.json").write_text(json.dumps(report), encoding="utf-8")
    return checkout / "rep.json"


def _extract_report(checkout: Path, monkeypatch, capsys) -> Path:
    """`klt extract inv.gds --deck sky130 --no-netlist` in the checkout."""
    shutil.copy(_INV_GDS, checkout / "inv.gds")
    monkeypatch.chdir(checkout)
    argv = ["extract", "inv.gds", "--deck", "sky130", "--no-netlist"]
    assert main([*argv, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["file"] == {"path": "inv.gds", "scope": "repo"}
    (checkout / "extract.json").write_text(json.dumps(report), encoding="utf-8")
    return checkout / "extract.json"


def _lvs_report(checkout: Path) -> Path:
    """The `_pair` fixture of `tests/test_lvs_output.py`, in the checkout."""
    pair = checkout / "pair"
    pair.mkdir()
    (pair / "layout.spice").write_text(_SPICE)
    (pair / "ref.spice").write_text(_SPICE)
    request = {
        "layout": {"netlist": "layout.spice", "top": "inv"},
        "reference": {"netlist": "ref.spice", "top": "inv"},
    }
    (pair / "request.json").write_text(json.dumps(request))
    report = run_lvs(str(pair / "request.json"))
    assert report["layout"] == {"path": "pair/layout.spice", "scope": "repo"}
    assert report["reference"] == {"path": "pair/ref.spice", "scope": "repo"}
    (pair / "lvs.json").write_text(json.dumps(report), encoding="utf-8")
    return pair / "lvs.json"


def test_erc_rerun_names_a_repo_scoped_file_outside_every_checkout(
    checkout, monkeypatch, capsys
):
    """The copied ERC report says which input it cannot resolve and why,
    never the false "committed report has no 'file' field to rerun"."""
    inside = _erc_report(checkout, monkeypatch, capsys)
    assert rerun_erc_report(str(inside))["status"] == "match"
    copy = _copy_outside(checkout)
    report_path = copy / "rep.json"
    monkeypatch.chdir(copy)

    with pytest.raises(ErcError) as excinfo:
        rerun_erc_report(str(report_path))

    message = str(excinfo.value)
    assert message == _unplaced("basic.gds", report_path)
    assert "no 'file' field" not in message
    _assert_cli_error(capsys, "erc", ["--check", str(report_path), "--rerun"], message)

    # The cheap check is unchanged: exit 3, and the layout line carries the hint.
    assert main(["erc", "--check", str(report_path), "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    by_field = {check["field"]: check for check in result["checks"]}
    assert by_field["provenance.spec.content_hash"]["match"] is True
    assert by_field["provenance.input.content_hash"]["input_not_found"]["hint"] == (
        'the recorded path is repo-scoped (scope: "repo") and resolves against '
        "the checkout containing the report, but no git checkout contains the "
        f"report's directory ({copy}); run --check on a report kept inside the "
        "checkout"
    )

    # `--check` still refuses ERC's positional inputs, so there is no override.
    with pytest.raises(SystemExit) as usage:
        main(["erc", "basic.gds", "spec.json", "--check", str(report_path), "--rerun"])
    assert usage.value.code == 2

    # The remedy the message names works: the copy as a checkout again.
    (copy / ".git").mkdir()
    assert rerun_erc_report(str(report_path))["status"] == "match"


def test_extract_rerun_names_a_repo_scoped_file_outside_every_checkout(
    checkout, monkeypatch, capsys
):
    """The copied Extract report gets the same diagnosis; the positional
    ``<file>`` still overrides the recorded path and reaches the comparison."""
    inside = _extract_report(checkout, monkeypatch, capsys)
    assert rerun_extract_report(str(inside))["status"] == "match"
    copy = _copy_outside(checkout)
    report_path = copy / "extract.json"

    with pytest.raises(ExtractError) as excinfo:
        rerun_extract_report(str(report_path))

    message = str(excinfo.value)
    assert message == _unplaced("inv.gds", report_path)
    assert "no 'file' field" not in message
    _assert_cli_error(
        capsys, "extract", ["--check", str(report_path), "--rerun"], message
    )

    # An explicit layout wins: the rerun runs and compares. Outside a checkout
    # the fresh report records that input `external`, which is the only drift.
    result = rerun_extract_report(str(report_path), input_path=str(copy / "inv.gds"))
    assert result["mode"] == "rerun"
    assert result["status"] == "drifted"
    assert {entry["field"].split(".")[0] for entry in result["drift"]} == {"file"}

    (copy / ".git").mkdir()
    assert rerun_extract_report(str(report_path))["status"] == "match"


def test_lvs_rerun_names_each_repo_scoped_input_outside_every_checkout(
    checkout, capsys
):
    """The copied LVS report names the side it cannot resolve. ``--layout``
    and ``--reference`` each rescue only their own side, so a one-sided
    override diagnoses the other; both together reach the comparison."""
    inside = _lvs_report(checkout)
    assert rerun_lvs_report(str(inside))["status"] == "match"
    copy = _copy_outside(checkout)
    report_path = copy / "pair" / "lvs.json"
    layout = str(copy / "pair" / "layout.spice")
    reference = str(copy / "pair" / "ref.spice")
    no_layout = _unplaced("pair/layout.spice", report_path, "layout")
    no_reference = _unplaced("pair/ref.spice", report_path, "reference")

    for overrides, message in (
        ({}, no_layout),
        ({"reference_path": reference}, no_layout),
        ({"layout_path": layout}, no_reference),
    ):
        with pytest.raises(LvsError) as excinfo:
            rerun_lvs_report(str(report_path), **overrides)
        assert str(excinfo.value) == message
        assert "field to rerun" not in message

    check = ["--check", str(report_path), "--rerun"]
    _assert_cli_error(capsys, "lvs", check, no_layout)
    _assert_cli_error(capsys, "lvs", [*check, "--reference", reference], no_layout)
    _assert_cli_error(capsys, "lvs", [*check, "--layout", layout], no_reference)

    # Both overrides: the rerun runs and compares. Outside a checkout the
    # fresh report records both inputs `external`, so the only drift is the
    # `{path, scope}` echoes of where the two netlists live.
    result = rerun_lvs_report(
        str(report_path), layout_path=layout, reference_path=reference
    )
    assert result["mode"] == "rerun"
    assert result["status"] == "drifted"
    drifted = {entry["field"] for entry in result["drift"]}
    assert {"layout.scope", "reference.scope"} <= drifted
    assert all(field.endswith((".path", ".scope")) for field in drifted)

    (copy / ".git").mkdir()
    assert rerun_lvs_report(str(report_path))["status"] == "match"


@pytest.mark.parametrize("echo", _NO_PATH_ECHOES)
def test_erc_rerun_keeps_the_no_file_message_for_an_echo_without_a_path(
    checkout, monkeypatch, capsys, echo
):
    """Nothing was recorded to resolve, checkout or not: the missing-field
    error stays, and the missing-checkout one stays reserved for a path."""
    _erc_report(checkout, monkeypatch, capsys)
    report_path = _copy_outside(checkout) / "rep.json"
    _set_echo(report_path, "file", echo)

    with pytest.raises(ErcError) as excinfo:
        rerun_erc_report(str(report_path))

    assert str(excinfo.value) == (
        f"committed report has no 'file' field to rerun: {report_path}"
    )


@pytest.mark.parametrize("echo", _NO_PATH_ECHOES)
def test_extract_rerun_keeps_the_no_file_message_for_an_echo_without_a_path(
    checkout, monkeypatch, capsys, echo
):
    _extract_report(checkout, monkeypatch, capsys)
    report_path = _copy_outside(checkout) / "extract.json"
    _set_echo(report_path, "file", echo)

    with pytest.raises(ExtractError) as excinfo:
        rerun_extract_report(str(report_path))

    assert str(excinfo.value) == (
        f"committed report has no 'file' field to rerun: {report_path}"
    )


@pytest.mark.parametrize("field", ["layout", "reference"])
@pytest.mark.parametrize("echo", _NO_PATH_ECHOES)
def test_lvs_rerun_keeps_the_no_field_message_for_an_echo_without_a_path(
    checkout, field, echo
):
    """The other side is supplied explicitly, so only the pathless echo is
    left unresolved: it is a missing field, not a missing checkout."""
    _lvs_report(checkout)
    copy = _copy_outside(checkout)
    report_path = copy / "pair" / "lvs.json"
    _set_echo(report_path, field, echo)
    other = {
        "layout": {"reference_path": str(copy / "pair" / "ref.spice")},
        "reference": {"layout_path": str(copy / "pair" / "layout.spice")},
    }[field]

    with pytest.raises(LvsError) as excinfo:
        rerun_lvs_report(str(report_path), **other)

    assert str(excinfo.value) == (
        f"committed report has no 'layout'/'reference' field to rerun: {report_path}"
    )


def test_rerun_of_a_missing_file_inside_a_checkout_is_not_a_missing_checkout(
    checkout, monkeypatch, capsys
):
    """Inside a checkout the recorded path resolves, so a file that is gone
    is each verb's own missing-input error, naming the path it looked for."""
    erc_report = _erc_report(checkout, monkeypatch, capsys)
    extract_report = _extract_report(checkout, monkeypatch, capsys)
    lvs_report = _lvs_report(checkout)
    (checkout / "basic.gds").unlink()
    (checkout / "inv.gds").unlink()
    (checkout / "pair" / "layout.spice").unlink()

    for rerun, error, report_path, missing in (
        (rerun_erc_report, ErcError, erc_report, "basic.gds"),
        (rerun_extract_report, ExtractError, extract_report, "inv.gds"),
        (rerun_lvs_report, LvsError, lvs_report, "pair/layout.spice"),
    ):
        with pytest.raises(error) as excinfo:
            rerun(str(report_path))
        message = str(excinfo.value)
        assert str(checkout / missing) in message
        assert "no git checkout contains" not in message
        assert "field to rerun" not in message

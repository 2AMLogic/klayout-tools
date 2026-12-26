"""Tests for the supported ``klayout`` module floor (issue #10822): the one
version comparison the connectivity verbs share, in
``klayout_tools._klayout_version_floor``, behind the ``build_identity`` entry
point each calls. This file holds the comparison itself and the ``klt
extract``/``klt lvs``/``klt pex`` callers; ``klt components``, ``klt erc``,
``klt power``, ``klt tap-distance`` and layout-input ``klt em`` (issue
#10842) are covered by the sibling ``tests/test_klayout_version_floor_verbs.py``,
so that both files stay under the size limit.

``pyproject.toml`` declares ``klayout>=0.30`` as a floor, but an install made
with ``--no-deps`` beside an older module bypasses it. On the
``klayout==0.28.17.post1`` distribution -- whose module reports
``0.28.17-1`` -- ``klt extract`` and ``klt lvs`` then died mid-run on
``Netlist.top_circuits()``, which that module does not have.

The CLI cases live here rather than beside the other ``klt extract``/``klt
lvs``/``klt pex`` tests because those modules sit at their file-size ratchet
ceiling; the layout and netlist fixtures are borrowed from them. The module
version is stubbed through ``build_identity.klayout_version``, the only thing
the check reads, while the real module stays whatever the host installed --
so these tests show what each verb says about a version, not what a 0.28
module would do.

``tmp_path`` is bound to ``lvs_tmp_repo``'s repo-seeding override, so a
committed ``--check --rerun`` report records a locatable input.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import lvs_tmp_repo
from klayout_tools import _klayout_version_floor as floor
from klayout_tools import build_identity, extract_batch, lvs_batch
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.pex import PexError, run_pex
from test_extract import _make_inverter_layout, _write_gds
from test_lvs import _INVERTER_SPICE, _write, _write_request
from test_pex import (
    _make_sky130_poly_resistor_layout,
    _write_schematic_dut,
    _write_testbench,
)
from test_pex import _write_request as _write_pex_request

tmp_path = lvs_tmp_repo.tmp_path

REPO_ROOT = Path(__file__).resolve().parent.parent

BELOW_FLOOR = "0.28.17-1"

AT_OR_ABOVE_THE_FLOOR = ["0.30", "0.30.0", "0.31.7", "1.0"]


def _stub_module_version(monkeypatch, version=BELOW_FLOOR):
    monkeypatch.setattr(build_identity, "klayout_version", lambda: version)


def _assert_names_the_floor(message: str, version: str = BELOW_FLOOR) -> None:
    assert version in message
    assert "klayout>=0.30" in message
    assert "pip install" in message


def _error_message(stderr: str, fmt: str, command: str) -> str:
    """The error ``stderr`` carries, read the way ``fmt`` writes it."""
    if fmt == "json":
        envelope = json.loads(stderr)
        assert envelope["schema_version"] == 1
        assert envelope["error"]["command"] == command
        return envelope["error"]["message"]
    assert stderr.startswith(f"klt {command}: ")
    return stderr


@pytest.mark.parametrize(
    "version, expected",
    [
        ("0.30", (0, 30)),
        ("0.30.14", (0, 30, 14)),
        (BELOW_FLOOR, (0, 28, 17)),
        ("0.28.17.post1", (0, 28, 17)),
        ("0.31.0rc2", (0, 31, 0)),
        ("0.30.14.dev1+local", (0, 30, 14)),
        (" 1.0rc1", (1, 0)),
        ("", None),
        ("dev", None),
        ("v0.30.1", None),
        (None, None),
    ],
)
def test_version_components_are_the_leading_dotted_decimals(version, expected):
    assert floor.klayout_version_components(version) == expected


def test_version_components_ignore_a_non_string():
    assert floor.klayout_version_components(28) is None  # type: ignore[arg-type]


def test_the_floor_is_the_declared_dependency_floor():
    """The floor is the one ``pyproject.toml`` declares: bumping either
    without the other fails here."""
    tomllib = pytest.importorskip("tomllib")
    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    (declared,) = [
        spec
        for spec in pyproject["project"]["dependencies"]
        if spec.startswith("klayout")
    ]

    assert declared == f"klayout>={floor.KLAYOUT_MIN_VERSION_TEXT}"
    assert floor.KLAYOUT_MIN_VERSION == (0, 30)


@pytest.mark.parametrize(
    "version",
    [BELOW_FLOOR, "0.28.17.post1", "0.28", "0.29.99", "0.2.30", "0.0.1"],
)
def test_a_below_floor_version_raises_the_callers_error(version):
    with pytest.raises(ValueError) as exc_info:
        floor.require_supported_klayout(version, ValueError)

    _assert_names_the_floor(str(exc_info.value), version)


@pytest.mark.parametrize(
    "version",
    [
        *AT_OR_ABOVE_THE_FLOOR,
        "0.30.post1",
        None,
        "",
        "dev",
        "v0.28.17",
    ],
)
def test_anything_else_never_raises(version):
    floor.require_supported_klayout(version, ValueError)


@pytest.mark.parametrize(
    "version",
    [
        "0.30.dev1",
        "0.30rc1",
        "0.30.0.dev3",
        "0.30.14.post2",
        "0.30.14+local",
        "0.31.0rc2",
        "1.0.0.dev0",
    ],
)
def test_a_prerelease_or_local_build_of_the_floor_or_later_never_raises(version):
    """A development, release-candidate or local build of the floor or of a
    later release is at or above the floor: only the leading dotted decimals
    are compared."""
    floor.require_supported_klayout(version, ValueError)


@pytest.mark.parametrize(
    "version", ["0.29.99rc1", "0.29.99.post1", "0.29.14+local", "0.29.99.dev2"]
)
def test_a_prerelease_or_local_build_below_the_floor_raises(version):
    with pytest.raises(ValueError) as exc_info:
        floor.require_supported_klayout(version, ValueError)

    _assert_names_the_floor(str(exc_info.value), version)


@pytest.mark.parametrize("error_cls", [ExtractError, LvsError])
def test_the_entry_point_raises_each_verbs_own_error(monkeypatch, error_cls):
    _stub_module_version(monkeypatch)

    with pytest.raises(error_cls, match="klayout>=0.30"):
        build_identity.require_supported_klayout(error_cls)


@pytest.mark.parametrize("version", ["0.30", "0.30.14", None])
def test_the_entry_point_passes_a_supported_or_unreadable_module(monkeypatch, version):
    _stub_module_version(monkeypatch, version)

    build_identity.require_supported_klayout(ExtractError)


def _inverter_gds(tmp_path: Path) -> str:
    return _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_extract_refuses_a_below_floor_module(tmp_path, monkeypatch, capsys, fmt):
    """`klt extract` names the installed version and the floor through the
    usual error path, before any extraction writes a netlist."""
    path = _inverter_gds(tmp_path)
    _stub_module_version(monkeypatch)
    capsys.readouterr()

    assert main(["extract", path, "--deck", "sky130", "--format", fmt]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    _assert_names_the_floor(_error_message(captured.err, fmt, "extract"))
    assert not (tmp_path / "inv.spice").exists()


def test_run_extract_refuses_a_below_floor_module(tmp_path, monkeypatch):
    path = _inverter_gds(tmp_path)
    _stub_module_version(monkeypatch)

    with pytest.raises(ExtractError) as exc_info:
        run_extract(path, "sky130")

    _assert_names_the_floor(str(exc_info.value))
    assert not (tmp_path / "inv.spice").exists()


@pytest.mark.parametrize("version", [*AT_OR_ABOVE_THE_FLOOR, None, "not-a-version"])
def test_extract_runs_as_before_at_or_above_the_floor(tmp_path, monkeypatch, version):
    """The floor is `>= 0.30`, not the tested point release: the floor itself,
    a later release, and an unresolvable or unparseable version all run."""
    path = _inverter_gds(tmp_path)
    _stub_module_version(monkeypatch, version)

    report = run_extract(path, "sky130")

    assert report["device_count"] == 2
    assert report["provenance"]["klayout_version"] == version


def test_cli_extract_check_rerun_refuses_a_below_floor_module(
    tmp_path, monkeypatch, capsys
):
    """`--check --rerun` re-runs `run_extract`, so the refusal rides the same
    error envelope; cheap `--check` runs no engine and is unchanged."""
    path = _inverter_gds(tmp_path)
    report = run_extract(path, "sky130", output=str(tmp_path / "inv.spice"))
    report_path = tmp_path / "inv.extract.json"
    report_path.write_text(json.dumps(report))
    _stub_module_version(monkeypatch)
    capsys.readouterr()

    argv = ["extract", "--check", str(report_path), "--format", "json"]
    assert main([*argv, "--rerun"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    _assert_names_the_floor(_error_message(captured.err, "json", "extract"))

    assert main(argv) == 0


def test_extract_backend_batch_submits_without_the_local_check(
    tmp_path, monkeypatch, capsys
):
    """`--backend batch` never runs `run_extract` on this host, so a
    below-floor module here does not block the submission."""
    path = _inverter_gds(tmp_path)
    _stub_module_version(monkeypatch)
    submitted = []

    def _submit(request, base_dir, **kwargs):
        submitted.append(request)
        return {"status": "submitted"}

    monkeypatch.setattr(extract_batch, "run_extract_batch", _submit)
    capsys.readouterr()

    argv = ["extract", path, "--deck", "sky130", "--backend", "batch"]
    assert main([*argv, "--format", "json"]) == 0

    assert len(submitted) == 1
    assert json.loads(capsys.readouterr().out) == {"status": "submitted"}


def _layout_request(tmp_path: Path, gds: str) -> str:
    """A self-matching `klt lvs` request: the reference is `klt extract`'s own
    output for the same layout."""
    reference = str(tmp_path / "ref.spice")
    run_extract(gds, "sky130", output=reference)
    return _write_request(
        tmp_path / "layout.json",
        {
            "layout": {"file": gds, "deck": "sky130"},
            "reference": {"netlist": reference},
        },
    )


def _netlist_request(tmp_path: Path, **extra) -> str:
    """A netlist-vs-netlist request with no ``top``: ``select_circuit`` picks
    each side's sole top circuit itself."""
    return _write_request(
        tmp_path / "netlists.json",
        {
            "layout": {"netlist": _write(tmp_path / "layout.spice", _INVERTER_SPICE)},
            "reference": {"netlist": _write(tmp_path / "ref.spice", _INVERTER_SPICE)},
            **extra,
        },
    )


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("input_kind", ["layout", "netlist"])
def test_cli_lvs_refuses_a_below_floor_module(
    tmp_path, monkeypatch, capsys, fmt, input_kind
):
    """`klt lvs` names the installed version and the floor through the usual
    error path, before any extraction or compare -- for a layout input, and
    for a netlist-only one, where ``select_circuit`` is what needs 0.30."""
    if input_kind == "layout":
        request = _layout_request(tmp_path, _inverter_gds(tmp_path))
    else:
        request = _netlist_request(tmp_path)
    _stub_module_version(monkeypatch)
    capsys.readouterr()

    assert main(["lvs", request, "--format", fmt]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    _assert_names_the_floor(_error_message(captured.err, fmt, "lvs"))


@pytest.mark.parametrize("engine", ["klayout", "netgen", "klayout-runset"])
def test_run_lvs_refuses_a_below_floor_module_for_every_engine(
    tmp_path, monkeypatch, engine
):
    """The floor is the package's, not one engine's."""
    request = _netlist_request(tmp_path, engine=engine)
    _stub_module_version(monkeypatch)

    with pytest.raises(LvsError) as exc_info:
        run_lvs(request)

    _assert_names_the_floor(str(exc_info.value))


@pytest.mark.parametrize("version", [*AT_OR_ABOVE_THE_FLOOR, None, "not-a-version"])
def test_lvs_runs_as_before_at_or_above_the_floor(tmp_path, monkeypatch, version):
    request = _netlist_request(tmp_path)
    _stub_module_version(monkeypatch, version)

    report = run_lvs(request)

    assert report["status"] == "match"
    assert report["provenance"]["klayout_version"] == version


def test_cli_lvs_check_rerun_refuses_a_below_floor_module(
    tmp_path, monkeypatch, capsys
):
    """`--check --rerun` re-runs `run_lvs`, so the refusal rides the same error
    envelope; cheap `--check` runs no engine and is unchanged."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(run_lvs(_netlist_request(tmp_path))))
    _stub_module_version(monkeypatch)
    capsys.readouterr()

    argv = ["lvs", "--check", str(report_path), "--format", "json"]
    assert main([*argv, "--rerun"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    _assert_names_the_floor(_error_message(captured.err, "json", "lvs"))

    assert main(argv) == 0


def test_lvs_backend_batch_submits_without_the_local_check(
    tmp_path, monkeypatch, capsys
):
    """`--backend batch` never runs `run_lvs` on this host, so a below-floor
    module here does not block the submission."""
    request = _netlist_request(tmp_path)
    _stub_module_version(monkeypatch)
    submitted = []

    def _submit(request, base_dir, **kwargs):
        submitted.append(request)
        return {"status": "match"}

    monkeypatch.setattr(lvs_batch, "run_lvs_batch", _submit)
    capsys.readouterr()

    assert main(["lvs", request, "--backend", "batch", "--format", "json"]) == 0

    assert len(submitted) == 1


def test_run_pex_refuses_a_below_floor_module_through_its_own_error(
    tmp_path, monkeypatch
):
    """`klt pex` extracts through `run_extract`, so the refusal arrives
    wrapped as every extraction failure is."""
    gds = _write_gds(_make_sky130_poly_resistor_layout(), tmp_path / "res.gds")
    dut = _write_schematic_dut(tmp_path / "dut.spice")
    testbench = _write_testbench(tmp_path / "testbench.spice", dut)
    request = _write_pex_request(tmp_path / "request.json", testbench)
    _stub_module_version(monkeypatch)

    with pytest.raises(PexError, match="extraction failed") as exc_info:
        run_pex(gds, [request], "sky130")

    _assert_names_the_floor(str(exc_info.value))
    assert isinstance(exc_info.value.__cause__, ExtractError)

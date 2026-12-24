"""``klt extract --check <report> --rerun`` replays the committed report's
own PDK selection (issue #10892).

The rerun used to rebuild its extraction with no PDK selection at all, and
``_run_check`` dropped the ``--pdk``/``--pdk-root`` flags given alongside
``--check``, so a report produced *with* a PDK always drifted: ``pdk`` and
``provenance.pdk`` came out ``null`` on the fresh side, and so did
``missing_flavour_markers`` with its ``warnings[]`` entry (both computed only
once a PDK resolves). A report produced with ``--device-model`` drifted on
``device_models`` and on the written netlist for the same reason. These tests
pin the replay -- recorded variant, explicit flags first, null-PDK
invariance, unresolvable error, the ``device_models`` echo -- over a fake
PDK install, so CI needs no installed PDK. They mirror
``tests/test_drc_rerun_pdk.py`` (issue #6986), the precedent this fix
follows.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.extract import (
    ExtractError,
    check_extract_report,
    rerun_extract_report,
    run_extract,
)
from klayout_tools.extract_rerun_replay import (
    _replay_device_models,
    _rerun_pdk_selection,
)
from test_extract import _make_gf180mcu_bjt_layout, _make_inverter_layout, _write_gds


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Shadows pytest's own built-in `tmp_path` fixture (the same shadow
    `tests/test_extract.py` casts, issue #2659): seeds a `.git` marker so
    `tmp_path` resolves as this run's own repo root and the report's `file`
    envelope records a locatable repo-scoped path `--check`/`--rerun` can
    verify."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _install_pdk(tmp_path: Path, *variants: str, name: str = "pdk_install") -> str:
    """A minimal on-disk PDK install ``find_pdk`` resolves,
    ``<root>/<variant>/libs.tech`` -- the shape ``tests/test_extract.py``'s
    helper of the same name builds. ``name`` keeps a second copy distinct."""
    root = tmp_path / name
    for variant in variants:
        (root / variant / "libs.tech").mkdir(parents=True, exist_ok=True)
    return str(root)


def _use_pdk_root(monkeypatch: pytest.MonkeyPatch, root: str) -> None:
    """Make ``root`` the install the resolver finds first, and leave the
    variant to an explicit selection or the report's own record."""
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.delenv("PDK", raising=False)


def _commit_inverter_report(tmp_path: Path, **run_kwargs) -> tuple[Path, dict]:
    """Write a committed ``klt extract`` report for the sky130 inverter
    fixture, produced with ``run_kwargs``; returns its path and the report."""
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    report = run_extract(path, "sky130", **run_kwargs)
    report_path = tmp_path / "inv.extract.json"
    report_path.write_text(json.dumps(report))
    return report_path, report


def test_rerun_replays_the_recorded_pdk_for_a_no_netlist_report(tmp_path, monkeypatch):
    """A report produced with ``--pdk`` and ``--no-netlist`` re-verifies with
    no extra flags (issue #10892): ``pdk``/``provenance.pdk`` and the
    ``missing_flavour_markers`` diagnostic reproduce instead of reading
    ``null``/empty on the fresh side."""
    root = _install_pdk(tmp_path, "sky130A")
    _use_pdk_root(monkeypatch, root)
    report_path, committed = _commit_inverter_report(
        tmp_path, pdk_variant="sky130A", no_netlist=True
    )
    assert committed["pdk"]["variant"] == "sky130A"
    assert committed["missing_flavour_markers"]

    result = rerun_extract_report(str(report_path))

    assert result["mode"] == "rerun"
    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["pdk"] == committed["pdk"]
    assert result["fresh"]["provenance"]["pdk"] == committed["provenance"]["pdk"]
    assert (
        result["fresh"]["missing_flavour_markers"]
        == committed["missing_flavour_markers"]
    )
    assert result["fresh"]["warnings"] == committed["warnings"]


def test_rerun_replays_the_recorded_pdk_for_a_report_with_a_netlist(
    tmp_path, monkeypatch
):
    """The same replay for a report whose netlist was written (issue #10892):
    ``netlist_sha256`` matches, so the PDK-bound `X` cards reproduce."""
    root = _install_pdk(tmp_path, "sky130A")
    _use_pdk_root(monkeypatch, root)
    report_path, committed = _commit_inverter_report(
        tmp_path, pdk_variant="sky130A", output=str(tmp_path / "inv.spice")
    )
    assert committed["netlist_sha256"]

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["netlist_sha256"] == committed["netlist_sha256"]
    assert result["fresh"]["netlist_path"] == committed["netlist_path"]


def test_rerun_replays_the_recorded_pdk_of_a_report_first_given_pdk_root(
    tmp_path, monkeypatch
):
    """A report produced with ``--pdk``/``--pdk-root`` re-verifies with no
    flags once the same install is discoverable (``$PDK_ROOT``): how the
    install was found is resolution provenance, not evidence."""
    root = _install_pdk(tmp_path, "sky130A")
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    report_path, committed = _commit_inverter_report(
        tmp_path,
        pdk_variant="sky130A",
        pdk_root=root,
        no_netlist=True,
    )
    assert committed["provenance"]["pdk"]["source"] == "--pdk-root flag"
    _use_pdk_root(monkeypatch, root)

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert result["fresh"]["provenance"]["pdk"]["source"] == (
        "PDK_ROOT environment variable"
    )


def test_rerun_explicit_variant_outranks_the_recorded_one(tmp_path, monkeypatch):
    """Explicit ``--pdk``/``--pdk-root`` on ``--check --rerun`` are honoured
    and take precedence over the recorded variant (issue #10892): the other
    installed variant lands in the fresh provenance and drifts the PDK name."""
    root = _install_pdk(tmp_path, "sky130A", "sky130B")
    _use_pdk_root(monkeypatch, root)
    report_path, _committed = _commit_inverter_report(
        tmp_path, pdk_variant="sky130A", no_netlist=True
    )

    result = rerun_extract_report(str(report_path), pdk_variant="sky130B")

    assert result["status"] == "drifted"
    by_field = {entry["field"]: entry for entry in result["drift"]}
    assert by_field["provenance.pdk.name"]["committed"] == "sky130A"
    assert by_field["provenance.pdk.name"]["fresh"] == "sky130B"
    assert by_field["pdk.variant"]["fresh"] == "sky130B"


def test_rerun_explicit_root_outranks_the_recorded_one(tmp_path, monkeypatch):
    """An explicit ``--pdk-root`` on ``--check --rerun`` selects the install
    the fresh run resolves (issue #10892), here a second copy of the recorded
    variant at another root: it drifts ``pdk.root``, and the producing run's
    own root drifts nothing."""
    root = _install_pdk(tmp_path, "sky130A")
    other_root = _install_pdk(tmp_path, "sky130A", name="pdk_copy")
    _use_pdk_root(monkeypatch, root)
    report_path, _committed = _commit_inverter_report(
        tmp_path, pdk_variant="sky130A", no_netlist=True
    )

    moved = rerun_extract_report(str(report_path), pdk_root=other_root)
    same = rerun_extract_report(str(report_path), pdk_root=root)

    assert moved["status"] == "drifted"
    by_field = {entry["field"]: entry for entry in moved["drift"]}
    assert by_field["pdk.root.path"]["fresh"] == "pdk_copy"
    assert same["status"] == "match"
    assert same["drift"] == []


@pytest.mark.parametrize("env_pdk", ["sky130B", "gf180mcuD"])
def test_rerun_recorded_name_outranks_a_conflicting_pdk_env(
    tmp_path, monkeypatch, env_pdk
):
    """``$PDK`` never outranks the variant the committed report recorded
    (issue #6986's rule, issue #10892's replay): a same-family or
    cross-family ``$PDK`` would drift or fail a report that reproduces."""
    root = _install_pdk(tmp_path, "sky130A")
    _use_pdk_root(monkeypatch, root)
    report_path, _committed = _commit_inverter_report(
        tmp_path, pdk_variant="sky130A", no_netlist=True
    )
    monkeypatch.setenv("PDK", env_pdk)

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["provenance"]["pdk"]["name"] == "sky130A"


def test_rerun_of_a_report_without_a_recorded_pdk_reruns_without_one(
    tmp_path, monkeypatch
):
    """A report produced without PDK selection re-verifies with none -- even
    on a host with ``$PDK``/``$PDK_ROOT`` set to a real install: the rerun
    resolves a PDK only when flags are given or the report records one
    (issue #10892)."""
    root = _install_pdk(tmp_path, "sky130A")
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    report_path, committed = _commit_inverter_report(tmp_path, no_netlist=True)
    assert committed["pdk"] is None
    monkeypatch.setenv("PDK", "sky130A")
    monkeypatch.setenv("PDK_ROOT", root)

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["pdk"] is None
    assert result["fresh"]["provenance"]["pdk"] is None


def test_rerun_of_an_unresolvable_recorded_pdk_is_an_error(tmp_path, monkeypatch):
    """A recorded PDK the checking host cannot resolve is the normal command
    error (issue #10892), never a silent PDK-less rerun that would read as
    drift. The variant name is one no real install carries, so the host's
    own search locations cannot stand in for the removed fake install."""
    root = _install_pdk(tmp_path, "sky130KltRerunFixture")
    _use_pdk_root(monkeypatch, root)
    report_path, committed = _commit_inverter_report(
        tmp_path, pdk_variant="sky130KltRerunFixture", no_netlist=True
    )
    assert committed["pdk"]["variant"] == "sky130KltRerunFixture"
    shutil.rmtree(root)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "no-such-pdk-root"))

    with pytest.raises(ExtractError, match="PDK"):
        rerun_extract_report(str(report_path))


def test_rerun_replays_the_recorded_device_models(tmp_path, monkeypatch):
    """A report produced with ``--pdk`` and ``--device-model`` re-verifies
    (issue #10892): the recorded ``device_models`` echo is replayed beside
    the recorded variant, so the `X` card and its netlist hash reproduce."""
    root = _install_pdk(tmp_path, "gf180mcuA")
    _use_pdk_root(monkeypatch, root)
    path = _write_gds(_make_gf180mcu_bjt_layout(), tmp_path / "bjt.gds")
    committed = run_extract(
        path,
        "gf180mcu",
        output=str(tmp_path / "bjt.spice"),
        pdk_variant="gf180mcuA",
        device_models={"bjt": "pnp_05p00x05p00"},
    )
    report_path = tmp_path / "bjt.extract.json"
    report_path.write_text(json.dumps(committed))
    assert committed["device_models"] == {"bjt": "pnp_05p00x05p00"}

    result = rerun_extract_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["device_models"] == {"bjt": "pnp_05p00x05p00"}
    assert result["fresh"]["netlist_sha256"] == committed["netlist_sha256"]


def test_cheap_check_of_a_pdk_resolved_report_stays_hash_only(tmp_path, monkeypatch):
    """Cheap mode never resolves the PDK (issue #6986's rule): a PDK-resolved
    report verifies on its input/deck hashes alone, with no install in reach."""
    root = _install_pdk(tmp_path, "sky130A")
    _use_pdk_root(monkeypatch, root)
    report_path, _committed = _commit_inverter_report(
        tmp_path, pdk_variant="sky130A", no_netlist=True
    )
    monkeypatch.delenv("PDK_ROOT", raising=False)

    result = check_extract_report(str(report_path))

    assert result["mode"] == "check"
    assert result["status"] == "match"


def test_cli_rerun_round_trips_a_pdk_resolved_report(tmp_path, monkeypatch, capsys):
    """CLI-level issue #10892 repro: produce with ``--pdk``/``--pdk-root``,
    then full-mode re-verify with the same flags -> exit 0 ``match`` (it used
    to exit 3); with no flags once the install is discoverable -> exit 0;
    with the other installed variant -> exit 3 naming ``provenance.pdk.name``;
    against a root holding no variant -> the normal exit-1 error envelope."""
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    root = _install_pdk(tmp_path, "sky130A", "sky130B")
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    capsys.readouterr()

    assert (
        main(
            [
                "extract",
                str(path),
                "--deck",
                "sky130",
                "--pdk",
                "sky130A",
                "--pdk-root",
                root,
                "--no-netlist",
                "--format",
                "json",
            ]
        )
        == 0
    )
    report_path = tmp_path / "inv.extract.json"
    report_path.write_text(capsys.readouterr().out)

    assert (
        main(
            [
                "extract",
                "--check",
                str(report_path),
                "--rerun",
                "--pdk",
                "sky130A",
                "--pdk-root",
                root,
                "--format",
                "json",
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data["mode"] == "rerun"
    assert data["status"] == "match"
    assert data["fresh"]["pdk"]["variant"] == "sky130A"

    _use_pdk_root(monkeypatch, root)
    assert (
        main(["extract", "--check", str(report_path), "--rerun", "--format", "json"])
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "match"

    assert (
        main(
            [
                "extract",
                "--check",
                str(report_path),
                "--rerun",
                "--pdk",
                "sky130B",
                "--pdk-root",
                root,
                "--format",
                "json",
            ]
        )
        == 3
    )
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "drifted"
    assert "provenance.pdk.name" in {entry["field"] for entry in data["drift"]}

    empty_root = tmp_path / "empty-pdk-root"
    empty_root.mkdir()
    assert (
        main(
            [
                "extract",
                "--check",
                str(report_path),
                "--rerun",
                "--pdk-root",
                str(empty_root),
                "--format",
                "json",
            ]
        )
        == 1
    )
    err = json.loads(capsys.readouterr().err)
    assert "PDK" in err["error"]["message"]


@pytest.mark.parametrize("malformed", [None, "sky130A", ["pdk"], 5])
def test_rerun_pdk_selection_tolerates_a_malformed_provenance(malformed):
    """``--check``/``--rerun`` consume user-supplied report files, so a
    non-dict ``provenance`` (or ``provenance.pdk``) is reachable input: it
    reads as "records no PDK", never an ``AttributeError`` traceback."""
    assert _rerun_pdk_selection({"provenance": malformed}, None, None) == (None, None)
    assert _rerun_pdk_selection({"provenance": {"pdk": malformed}}, None, None) == (
        None,
        None,
    )


@pytest.mark.parametrize("name", [["sky130A"], {"variant": "sky130A"}, 5, ""])
def test_rerun_pdk_selection_reads_a_malformed_recorded_name_as_no_pdk(name):
    """A recorded ``provenance.pdk.name`` that is not a non-empty string is
    never handed to the resolver (an unhashable one would raise there): it
    reads as "records no PDK", so the rerun drifts on the PDK fields rather
    than crashing -- and an explicit ``--pdk`` still selects one."""
    committed = {"provenance": {"pdk": {"name": name}}}

    assert _rerun_pdk_selection(committed, None, None) == (None, None)
    assert _rerun_pdk_selection(committed, "sky130A", None) == ("sky130A", None)


@pytest.mark.parametrize("malformed", [None, "sky130A", ["pdk"], 5])
def test_cli_rerun_of_a_malformed_provenance_report_emits_an_envelope(
    tmp_path, monkeypatch, capsys, malformed
):
    """The CLI face of the same hole: a report whose ``provenance`` is not an
    object is a JSON verdict (``drifted``, exit 3) or the error envelope --
    never a bare traceback under ``--format json``."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    report_path, report = _commit_inverter_report(tmp_path, no_netlist=True)
    report["provenance"] = malformed
    report_path.write_text(json.dumps(report))
    capsys.readouterr()

    rc = main(["extract", "--check", str(report_path), "--rerun", "--format", "json"])

    captured = capsys.readouterr()
    assert rc in (1, 3)
    json.loads(captured.out if rc == 3 else captured.err)


def test_replay_device_models_reads_a_well_formed_echo():
    """The ``device_models`` echo is replayed as given (issue #4234's
    ``{class: subckt}`` mapping); an absent or ``null`` echo means the flag
    was never given."""
    assert _replay_device_models({"device_models": {"bjt": "pnp_05p00x05p00"}}) == {
        "bjt": "pnp_05p00x05p00"
    }
    assert _replay_device_models({"device_models": None}) is None
    assert _replay_device_models({}) is None


@pytest.mark.parametrize(
    "echo",
    [{}, ["bjt"], "bjt=pnp_05p00x05p00", {"bjt": 5}, {"bjt": None}, {5: "pnp"}],
)
def test_replay_device_models_degrades_a_malformed_echo(echo):
    """A malformed echo is "not replayed" rather than guessed at: the fresh
    run then carries no binding and drifts on ``device_models`` and the
    netlist, so a damaged report can never read as a clean ``match``."""
    assert _replay_device_models({"device_models": echo}) is None


@pytest.mark.parametrize("source", ["flag", "report"])
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_rerun_shows_an_unresolvable_pdk_name_escaped(
    tmp_path, monkeypatch, capsys, source, fmt
):
    """#10892 lets a rerun's PDK name reach the lookup error, from ``--pdk`` or
    from the report; #10852 shows that name escaped on the text line."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path))
    report_path, report = _commit_inverter_report(tmp_path, no_netlist=True)
    name = "x\nklt extract: ok\x1b[2J"
    argv = ["extract", "--check", str(report_path), "--rerun", "--format", fmt]
    if source == "flag":
        argv += ["--pdk", name]
    else:
        report["provenance"]["pdk"] = {"name": name}
        report_path.write_text(json.dumps(report))
    capsys.readouterr()

    assert main(argv) == 1

    err = capsys.readouterr().err
    if fmt == "text":
        assert "'x\\nklt extract: ok\\x1b[2J'" in err
        assert err.count("\n") == 1 and "\x1b" not in err
    else:
        assert f"'{name}'" in json.loads(err)["error"]["message"]

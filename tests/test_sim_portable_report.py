"""``klt sim --portable-paths``: the kept-artifact paths, the plot paths and
the free-text fields that quote a host path (issue #10968).

The engine-path half of the flag (#10937) is ``test_sim_portable_paths.py``
and the rewrite on synthetic reports is
``test_sim_portable_report_rewrite.py``; these pin the rest of a flagged
report through the CLI, on every backend: a corner report names its
artifacts directory in ``outdir`` and writes every artifact path relative
to it, and the include errors, diagnostic messages and a dry run's paths
name no host directory either, so ``klt env-provenance lint-envelope`` (and
so ``scan``) passes on the ``--report-out`` copy.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run, fake_completed
from klayout_tools import sim_set
from klayout_tools.cli import main
from test_sim import _stub_subprocess_run_with_waveform
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_portable_paths import (
    _CORNER_REQUEST,
    _HOME_BINARY,
    _PASSING_LOG,
    _REPORT,
    _checkout,
    _run,
    _scan,
)
from test_sim_report_out import _report

_HOME_CHECKOUT = "/home/someone/chip"
_BODY = ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"
_POINTS = [(0.0, 1.0), (1e-9, 1.0), (2e-9, 1.0)]
_PLOT = "default_novdd_27C__v_out.svg"

#: An ngspice-47 abort over a netlist whose first line is a title, in the
#: captured shape ``test_sim_netlist_title_line.py`` pins the classifier on.
_TITLE_LINE_LOG = (
    "\nNote: No compatibility mode selected!\n\n\nCircuit: * top\n\n"
    "Error on line 1 or its substitute:\n"
    "  simple title here\n"
    "Unable to find definition of model \n"
    "    Simulation interrupted due to error!\n\n"
)


def _keep_artifacts(request: Path, *, netlist: str = "body.spice", **options) -> Path:
    """Rewrite ``request`` so the corner's files are kept."""
    request.write_text(
        json.dumps(
            {
                **_CORNER_REQUEST,
                "netlist": netlist,
                "options": {"ngspice_binary": _HOME_BINARY, **options},
            }
        )
    )
    return request


def _sweep(capsys, request: Path, *flags: str) -> dict:
    """:func:`test_sim_portable_paths._run` for a sweep that may exit 3/4:
    the report is still the success envelope on stdout and in the file."""
    report_file = request.parent / _REPORT
    main(
        [
            "sim",
            str(request),
            "--backend",
            "local",
            "--format",
            "json",
            "--report-out",
            str(report_file),
            *flags,
        ]
    )
    stdout = capsys.readouterr().out
    assert report_file.read_text() == stdout
    return json.loads(stdout)


def _lint(capsys, report: Path) -> list[dict]:
    """``klt env-provenance lint-envelope``'s findings on ``report``."""
    code = main(["env-provenance", "lint-envelope", "--format", "json", str(report)])
    payload = json.loads(capsys.readouterr().out)
    assert code == (3 if payload["finding_count"] else 0)
    return [finding for entry in payload["files"] for finding in entry["findings"]]


def _artifact_paths(report: dict) -> list[str]:
    """Every path-valued ``corners[].artifacts`` entry, plots included."""
    return [
        value
        for corner in report["corners"]
        for key, value in corner["artifacts"].items()
        if isinstance(value, str)
    ] + _corner_plot_paths(report)


def _corner_plot_paths(report: dict) -> list[str]:
    return [
        plot["path"]
        for corner in report["corners"]
        for plot in corner["artifacts"].get("plots") or ()
    ]


def _plot_paths(report: dict) -> list[str]:
    """Every path a ``--plot`` run names an SVG by."""
    return [
        *[plot["path"] for plot in report["plots"]],
        *[entry["plot"] for entry in report["measurements"] if entry.get("plot")],
        *_corner_plot_paths(report),
    ]


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
@pytest.mark.parametrize(
    "outdir",
    [None, "runs/amp", "ABS:runs/amp"],
    ids=["default", "relative", "absolute"],
)
def test_flagged_report_names_kept_artifacts_relative_to_its_outdir(
    tmp_path, monkeypatch, capsys, backend, outdir
):
    request = _keep_artifacts(
        _checkout(tmp_path, monkeypatch, "options.ngspice_binary"), keep_artifacts=True
    )
    # An absolute `-o` inside the checkout is reported by where it is.
    expected = (outdir or "").removeprefix("ABS:") or ".klt/sim"
    given = str(tmp_path / expected) if outdir and outdir.startswith("ABS:") else outdir
    flags = ["-o", given] if given else []
    base = tmp_path / expected

    plain = _run(capsys, request, *flags, backend=backend)
    flagged = _run(capsys, request, *flags, "--portable-paths", backend=backend)

    assert "outdir" not in plain
    assert all(Path(path).is_absolute() for path in _artifact_paths(plain))
    assert flagged["outdir"] == {"path": expected, "scope": "repo"}
    assert sorted(_artifact_paths(flagged)) == sorted(
        str(Path(path).relative_to(base)) for path in _artifact_paths(plain)
    )
    for plain_corner, corner in zip(plain["corners"], flagged["corners"], strict=True):
        # Only the path strings change; ``null`` and ``raw_bytes`` pass through.
        assert {
            k: v for k, v in corner["artifacts"].items() if not isinstance(v, str)
        } == {
            k: v for k, v in plain_corner["artifacts"].items() if not isinstance(v, str)
        }
    for path in _artifact_paths(flagged):
        assert not Path(path).is_absolute()
        assert (base / path).is_file()
    assert _lint(capsys, request.parent / _REPORT) == []


def test_flagged_report_with_directories_outside_the_checkout_names_no_path(
    tmp_path, monkeypatch, capsys
):
    """An absolute ``-o`` and ``--plot`` outside the checkout: the report
    withholds the directory (``scope: "external"``) and still writes every
    path relative to it, so the caller -- who chose it -- resolves them."""
    checkout = tmp_path / "chip"
    checkout.mkdir()
    request = _keep_artifacts(
        _checkout(checkout, monkeypatch, "options.ngspice_binary"), keep_artifacts=True
    )
    _stub_subprocess_run_with_waveform(
        monkeypatch, points=_POINTS, log_text=_PASSING_LOG
    )
    outside = tmp_path / "elsewhere"
    outdir, plots = outside / "run", outside / "plots"

    flagged = _run(
        capsys, request, "--portable-paths", "-o", str(outdir), "--plot", str(plots)
    )

    assert flagged["outdir"] == {"path": None, "scope": "external"}
    assert flagged["netlist"] == {"path": "body.spice", "scope": "repo"}
    paths = [*_artifact_paths(flagged), *_plot_paths(flagged)]
    assert paths and all(not Path(path).is_absolute() for path in paths)
    assert all((outdir / path).is_file() for path in _artifact_paths(flagged))
    assert all(
        Path(os.path.normpath(outdir / path)) == plots / _PLOT
        for path in _plot_paths(flagged)
    )
    assert _lint(capsys, request.parent / _REPORT) == []


@pytest.mark.parametrize("plot", ["plots", "chip/plots", "results (rev A)/plots", None])
def test_flagged_plot_paths_resolve_from_the_outdir(
    tmp_path, monkeypatch, capsys, plot
):
    request = _keep_artifacts(
        _checkout(tmp_path, monkeypatch, "options.ngspice_binary"), keep_artifacts=True
    )
    _stub_subprocess_run_with_waveform(
        monkeypatch, points=_POINTS, log_text=_PASSING_LOG
    )
    plot_dir = plot or str(tmp_path / "plots")
    base = tmp_path / ".klt/sim"

    flagged = _run(capsys, request, "--portable-paths", "--plot", plot_dir)

    paths = _plot_paths(flagged)
    assert len(paths) == 3 and len(set(paths)) == 1
    assert paths[0] == "../../" + (plot or "plots") + "/" + _PLOT
    assert all(not Path(p).is_absolute() and (base / p).is_file() for p in paths)
    assert all((base / p).is_file() for p in _artifact_paths(flagged))
    assert _lint(capsys, request.parent / _REPORT) == []

    (tmp_path / "elsewhere").mkdir()
    for cwd in (tmp_path, tmp_path / "elsewhere"):
        monkeypatch.chdir(cwd)
        argv = ["sim", str(request), "--backend", "local", "--portable-paths"]
        assert main([*argv, "--plot", str(tmp_path / (plot or "plots"))]) == 0
        links = [
            line.split("plot: ", 1)[1]
            for line in capsys.readouterr().out.splitlines()
            if line.strip().startswith("plot: ")
        ]
        assert links and all(
            Path(link).samefile(tmp_path / (plot or "plots") / _PLOT) for link in links
        )
    monkeypatch.chdir(tmp_path)

    plain = _run(capsys, request, "--plot", plot_dir)

    assert set(_plot_paths(plain)) == {os.path.join(plot_dir, _PLOT)}


def test_symlinked_outdir_names_the_rendered_plots(tmp_path, monkeypatch, capsys):
    request = _keep_artifacts(
        _checkout(tmp_path, monkeypatch, "options.ngspice_binary"), keep_artifacts=True
    )
    _stub_subprocess_run_with_waveform(
        monkeypatch, points=_POINTS, log_text=_PASSING_LOG
    )
    base = tmp_path / "longer/nested/run"
    base.mkdir(parents=True)
    (tmp_path / "alias").symlink_to(base, target_is_directory=True)

    report = _run(capsys, request, "-o", "alias", "--plot", "plots", "--portable-paths")

    assert report["outdir"] == {"scope": "repo", "path": "longer/nested/run"}
    paths = _plot_paths(report)
    assert len(paths) == 3
    for path in paths:
        assert (base / path).samefile(tmp_path / "plots" / _PLOT)
    assert all((base / path).is_file() for path in _artifact_paths(report))


@pytest.mark.parametrize("inside", [True, False], ids=["inside-checkout", "outside"])
def test_flagged_report_rewrites_include_errors_and_diagnostic_messages(
    tmp_path, monkeypatch, capsys, inside
):
    checkout = tmp_path / "chip design"
    checkout.mkdir()
    request = _keep_artifacts(
        _checkout(checkout, monkeypatch, "options.ngspice_binary"), keep_artifacts=True
    )
    netlist = checkout / "body deck.spice" if inside else tmp_path / "tb.spice"
    netlist.write_text('Simple title here\n.include "missing model.lib"\n' + _BODY)
    request = _keep_artifacts(
        request, keep_artifacts=True, netlist=os.path.relpath(netlist, checkout)
    )
    _stub_subprocess_run(monkeypatch, log_text=_TITLE_LINE_LOG)
    # The run names the netlist as the request spelled it, joined onto the
    # request's directory -- not normalised.
    named = os.path.join(checkout, os.path.relpath(netlist, checkout))
    missing = os.path.normpath(
        os.path.join(os.path.dirname(named), "missing model.lib")
    )
    expected = netlist.name

    plain = _sweep(capsys, request)
    flagged = _sweep(capsys, request, "--portable-paths")

    (identity,) = [plain["environment"]["netlist_identity_error"]]
    assert named in identity and missing in identity
    (title,) = [
        d["message"]
        for corner in plain["corners"]
        for d in corner["diagnostics"]
        if d["code"] == "netlist_title_line"
    ]
    assert f"-- {named}:1 reads" in title
    assert str(tmp_path) not in json.dumps(flagged)
    assert flagged["environment"]["netlist_identity_error"] == identity.replace(
        named, expected
    ).replace(missing, "missing model.lib").replace(
        os.path.dirname(named), "." if inside else tmp_path.name
    )
    (rewritten,) = [
        d["message"]
        for corner in flagged["corners"]
        for d in corner["diagnostics"]
        if d["code"] == "netlist_title_line"
    ]
    assert rewritten == title.replace(f"-- {named}:1", f"-- {expected}:1")
    assert _lint(capsys, request.parent / _REPORT) == []


@pytest.mark.parametrize(
    "target",
    ["C:/Users/sample/models/chip.lib", r"C:\Users\sample user\my models\chip.lib"],
)
def test_foreign_include_uses_its_basename_in_the_saved_report(
    tmp_path, monkeypatch, capsys, target
):
    request = _checkout(tmp_path, monkeypatch, "options.ngspice_binary")
    (tmp_path / "body.spice").write_text(f'.include "{target}"\n' + _BODY)
    _stub_subprocess_run(
        monkeypatch, log_text=f"Error: Could not find include file {target}\n"
    )

    report = _sweep(capsys, request, "--portable-paths")

    for key in ("netlist_identity_error", "netlist_closure_error"):
        message = report["environment"][key]
        assert "target 'chip.lib'" in message
        assert "looked for 'chip.lib'" in message
    message = next(
        d["message"]
        for d in report["corners"][0]["diagnostics"]
        if d["code"] == "missing_include"
    )
    assert "Could not find include file chip.lib" in message
    assert _scan(capsys, request.parent / _REPORT)[0] == 0
    assert _lint(capsys, request.parent / _REPORT) == []


def test_flagged_dry_run_names_no_absolute_path(tmp_path, monkeypatch, capsys):
    request = _checkout(tmp_path, monkeypatch, "options.ngspice_binary")

    plain = _run(capsys, request, "--dry-run")
    flagged = _run(capsys, request, "--dry-run", "--portable-paths")

    assert plain["netlist"] == str(tmp_path / "body.spice")
    assert flagged["netlist"] == "body.spice"
    assert {k: v for k, v in flagged.items() if k != "netlist"} == {
        k: v for k, v in plain.items() if k != "netlist"
    }
    assert _lint(capsys, request.parent / _REPORT) == []


def test_unset_include_diagnostic_keeps_the_repo_relative_source(
    tmp_path, monkeypatch, capsys
):
    checkout = tmp_path / "chip design"
    checkout.mkdir()
    request = _checkout(checkout, monkeypatch, "options.ngspice_binary")
    monkeypatch.delenv("KLT_UNSET_INCLUDE", raising=False)
    (checkout / "body.spice").write_text(
        '.include "$KLT_UNSET_INCLUDE/model.lib"\n' + _BODY
    )

    report = _sweep(capsys, request, "--portable-paths")

    diagnostics = report["corners"][0]["diagnostics"]
    assert any(
        d["message"].startswith("body.spice line 1: .include target ")
        for d in diagnostics
    )


def test_flagged_batch_report_names_its_installed_artifacts(
    tmp_path, monkeypatch, capsys
):
    """A ``batch`` report's kept artifacts are installed under the client's
    artifacts directory before the report returns, so the same rule covers
    them."""
    (tmp_path / ".git").mkdir()
    corner_ids = ("tt_1.800_-40", "tt_1.800_125")
    remote_root = "/var/tmp/eda-x/outputs/artifacts"
    document = json.loads(_sim_report(corner_ids=corner_ids))
    outputs: dict[str, str] = {}
    for corner in document["corners"]:
        cid = corner["corner_id"]
        corner["artifacts"] = {
            "log": f"{remote_root}/{cid}.log",
            "deck": f"{remote_root}/{cid}.cir",
            "raw": None,
            "waveform": None,
        }
        outputs[f"artifacts/{cid}.log"] = "log"
        outputs[f"artifacts/{cid}.cir"] = "* deck"
    outputs["report.json"] = json.dumps(document)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = outputs
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _write_request(
        tmp_path, _batch_request(tmp_path, options={"keep_artifacts": True})
    )
    report_file = tmp_path / _REPORT

    # Exit 4: the fixture's corners carry no measurements, so nothing was
    # checked -- the report is still the success envelope on stdout.
    assert (
        main(
            [
                "sim",
                str(request),
                "--portable-paths",
                "--format",
                "json",
                "--report-out",
                str(report_file),
            ]
        )
        == 4
    )
    assert report_file.read_text() == capsys.readouterr().out
    flagged = json.loads(report_file.read_text())

    assert flagged["outdir"] == {"path": ".klt/sim", "scope": "repo"}
    base = tmp_path / ".klt/sim"
    for corner, cid in zip(flagged["corners"], corner_ids, strict=True):
        assert corner["artifacts"] == {
            "log": f"{cid}.log",
            "deck": f"{cid}.cir",
            "raw": None,
            "waveform": None,
        }
        assert (base / f"{cid}.log").read_text() == "log"
        assert (base / f"{cid}.cir").read_text() == "* deck"
    assert _lint(capsys, report_file) == []


@pytest.mark.parametrize("portable", [True, False], ids=["portable", "plain"])
def test_set_member_reports_name_their_artifact_directories(
    tmp_path, monkeypatch, capsys, portable
):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.chdir(bundle)
    (bundle / ".git").mkdir()
    Path("reports").mkdir()

    def run(path, *, artifacts_dir, **kwargs):
        report = _report(n=1)
        report["environment"] = {"backend": {"resolved": "batch"}}
        report["netlist"] = {"path": path, "scope": "repo"}
        report["corners"][0]["artifacts"] = {
            "deck": os.path.join(artifacts_dir, "tt", "corner.cir"),
            "log": None,
        }
        Path(artifacts_dir, "tt").mkdir(parents=True, exist_ok=True)
        Path(artifacts_dir, "tt", "corner.cir").write_text("* deck\n")
        return report

    monkeypatch.setattr(
        "klayout_tools.cli.sim_cmd.run_sim_set",
        lambda paths, **kw: sim_set.run_sim_set(paths, run=run, **kw),
    )
    argv = [
        "sim",
        "--batch-set",
        "a.json",
        "b.json",
        "--format",
        "json",
        "--report-out",
        "reports/aggregate.json",
        *(["--portable-paths"] if portable else []),
    ]

    assert main(argv) == 0
    entries = json.loads(Path("reports/aggregate.json").read_text())["requests"]
    assert [entry["status"] for entry in entries] == ["pass", "pass"]
    for entry in entries:
        member = json.loads((bundle / "reports" / entry["report"]).read_text())
        stem = Path(entry["request"]).stem
        assert member["netlist"] == {"path": entry["request"], "scope": "repo"}
        deck = member["corners"][0]["artifacts"]["deck"]
        if portable:
            assert member["outdir"] == {"path": f".klt/sim/{stem}", "scope": "repo"}
            assert deck == "tt/corner.cir"
            assert (bundle / ".klt/sim" / stem / deck).is_file()
        else:
            assert "outdir" not in member
            assert Path(deck).is_absolute()

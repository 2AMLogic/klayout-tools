"""``klt sim --portable-paths``: the rewrite itself, on reports no run
produced (issue #10968).

The end-to-end half -- a flagged report's ``outdir``, kept-artifact and plot
paths through the CLI, on every backend -- is
``test_sim_portable_report.py``; these pin the remaining rules directly on
``sim_portable.portable_report``: the unflagged report is returned as is,
the free-text and whole-value rewrites, and what the flag leaves alone.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from klayout_tools import env_provenance, sim_artifact_paths, sim_portable
from klayout_tools.cli import main
from test_sim import _stub_subprocess_run_with_waveform
from test_sim_portable_paths import _PASSING_LOG, _REPORT, _checkout, _run
from test_sim_portable_report import (
    _HOME_CHECKOUT,
    _PLOT,
    _POINTS,
    _keep_artifacts,
    _lint,
)
from test_sim_report_out import _report


def _home_report() -> dict:
    return {
        **_report(n=1),
        "environment": {
            "netlist_identity_error": (
                f"netlist '{_HOME_CHECKOUT}/tb.spice' line 6: `.include` target "
                "'/home/someone/pdk/x.lib' does not resolve (looked for "
                f"'{_HOME_CHECKOUT}/x.lib')"
            ),
            "remote": {"worker_environment": {"pdk": {"root": "/opt/fleet/pdk"}}},
        },
        "corners": [
            {
                "corner_id": "tt/1.8/27",
                "diagnostics": [
                    {
                        "code": "netlist_title_line",
                        "message": (
                            f"rejected it -- {_HOME_CHECKOUT}/tb.spice:1 reads `x`"
                        ),
                    }
                ],
                "artifacts": {
                    "deck": f"{_HOME_CHECKOUT}/.klt/sim/tt_1v8_27/corner.cir",
                    "log": None,
                    "raw_bytes": 7,
                },
            }
        ],
    }


def test_unflagged_report_is_returned_untouched():
    report = _home_report()
    original = copy.deepcopy(report)

    assert (
        sim_portable.portable_report(
            report, enabled=False, request=f"{_HOME_CHECKOUT}/tb.request.json"
        )
        == original
    )


def test_report_from_a_home_checkout_names_no_home_path():
    report = _home_report()
    remote = copy.deepcopy(report["environment"]["remote"])

    portable = sim_portable.portable_report(
        report, enabled=True, request=f"{_HOME_CHECKOUT}/tb.request.json"
    )

    # No checkout is reachable from a path that is not on this machine, so
    # nothing can be relative to one: the directory is withheld and every
    # path that is not an artifact is a basename.
    assert portable["outdir"] == {"path": None, "scope": "external"}
    assert portable["corners"][0]["artifacts"] == {
        "deck": "tt_1v8_27/corner.cir",
        "log": None,
        "raw_bytes": 7,
    }
    assert portable["environment"]["netlist_identity_error"] == (
        "netlist 'tb.spice' line 6: `.include` target 'x.lib' does not resolve "
        "(looked for 'x.lib')"
    )
    assert portable["corners"][0]["diagnostics"][0]["message"] == (
        "rejected it -- tb.spice:1 reads `x`"
    )
    assert portable["environment"]["remote"] == remote
    assert env_provenance.find_leaks(json.dumps(portable)) == []
    assert env_provenance.find_absolute_path_fields(portable) == []


@pytest.mark.parametrize("symlink", [False, True], ids=["direct", "symlink"])
def test_repo_outdir_withholds_external_plot_paths(
    tmp_path, monkeypatch, capsys, symlink
):
    checkout = tmp_path / "chip"
    checkout.mkdir()
    request = _keep_artifacts(
        _checkout(checkout, monkeypatch, "options.ngspice_binary"), keep_artifacts=True
    )
    _stub_subprocess_run_with_waveform(
        monkeypatch, points=_POINTS, log_text=_PASSING_LOG
    )
    plots = tmp_path / "home" / "private-plot-user" / "plots"
    plots.mkdir(parents=True)
    plot_arg = plots
    if symlink:
        plot_arg = checkout / "plot-link"
        plot_arg.symlink_to(plots, target_is_directory=True)
    flags = ["--portable-paths", "--plot", str(plot_arg)]

    report = _run(capsys, request, *flags)

    assert report["outdir"] == {"path": ".klt/sim", "scope": "repo"}
    assert [p["path"] for p in report["plots"]] == [None]
    corner = report["corners"][0]
    assert [p["path"] for p in corner["artifacts"]["plots"]] == [None]
    assert report["measurements"][0]["plot"] is None
    assert (checkout / ".klt/sim" / corner["artifacts"]["deck"]).is_file()
    saved = (checkout / _REPORT).read_text()
    assert "private-plot-user" not in saved
    assert env_provenance.find_leaks(saved) == []
    assert env_provenance.find_absolute_path_fields(report) == []
    assert _lint(capsys, checkout / _REPORT) == []

    assert main(["sim", str(request), "--backend", "local", *flags]) == 0
    links = [
        line.split("plot: ", 1)[1]
        for line in capsys.readouterr().out.splitlines()
        if line.strip().startswith("plot: ")
    ]
    assert links and all(Path(link).samefile(plots / _PLOT) for link in links)


def test_flagged_dry_run_rewrites_its_whole_value_paths(tmp_path):
    (tmp_path / ".git").mkdir()
    pdk = tmp_path.parent / "pdk"
    report = {
        "dry_run": True,
        "netlist": str(tmp_path / "tb.spice"),
        "models_lib": str(pdk / "sky130.lib.spice"),
        "staged_includes": [
            {
                "name": "dut.spice",
                "source_path": str(tmp_path / "dut.spice"),
                "sha256": "a",
            }
        ],
        "staged_files": [
            {"name": "m.lib", "source_path": str(pdk / "m.lib"), "sha256": "b"}
        ],
        "warnings": [f"staged include {pdk / 'older.lib'} comes from another PDK tree"],
        "units": [],
    }

    portable = sim_portable.portable_report(
        report, enabled=True, request=str(tmp_path / "tb.request.json")
    )

    assert portable["netlist"] == "tb.spice"
    assert portable["models_lib"] == "sky130.lib.spice"
    assert [e["source_path"] for e in portable["staged_includes"]] == ["dut.spice"]
    assert [e["source_path"] for e in portable["staged_files"]] == ["m.lib"]
    assert portable["warnings"] == [
        "staged include older.lib comes from another PDK tree"
    ]
    assert env_provenance.find_absolute_path_fields(portable) == []


def test_flagged_list_report_keeps_its_own_outdir_and_unit_paths(tmp_path):
    (tmp_path / ".git").mkdir()
    report = {
        "mode": "decks",
        "outdir": {"path": ".klt/sim/decks/x", "scope": "repo"},
        "units": [{"id": "u", "stdout": "u/stdout.bin"}],
        "environment": {},
    }

    portable = sim_portable.portable_report(
        report,
        enabled=True,
        request=str(tmp_path / "d.json"),
        outdir=str(tmp_path / "elsewhere"),
    )

    assert portable == report


@pytest.mark.parametrize("name", ["team's chips", "teams' chips", 'the "a" chips'])
def test_a_quote_in_a_directory_name_does_not_end_the_path(tmp_path, name):
    checkout = tmp_path / name
    (checkout / ".git").mkdir(parents=True)
    body = checkout / "sub" / "body.spice"
    missing = checkout / "sub" / "missing.lib"
    report = {
        "environment": {
            "netlist_identity_error": (
                f"netlist '{body}' line 2: `.include` target 'missing.lib' does "
                f"not resolve (looked for '{missing}'). Fix it"
            ),
            "netlist_closure_error": (
                f"cannot read netlist file '{body}': [Errno 2] gone "
                f"(included from '{body}' line 3)"
            ),
        },
    }

    portable = sim_portable.portable_report(
        report, enabled=True, request=str(checkout / "request.json")
    )

    assert portable["environment"] == {
        "netlist_identity_error": (
            "netlist 'sub/body.spice' line 2: `.include` target 'missing.lib' "
            "does not resolve (looked for 'sub/missing.lib'). Fix it"
        ),
        "netlist_closure_error": (
            "cannot read netlist file 'sub/body.spice': [Errno 2] gone "
            "(included from 'sub/body.spice' line 3)"
        ),
    }


def test_two_quoted_paths_in_other_prose_stay_two_fields(tmp_path):
    (tmp_path / ".git").mkdir()
    report = {
        "diagnostics": [
            {"message": f"'{tmp_path}/a.lib' then '{tmp_path}/b.lib' line 1"}
        ]
    }

    portable = sim_portable.portable_report(
        report, enabled=True, request=str(tmp_path / "request.json")
    )

    assert portable["diagnostics"][0]["message"] == "'a.lib' then 'b.lib' line 1"


def test_rebasing_shards_preserves_their_artifact_references():
    """``corners[].passes[].raw`` is a kept artifact path too, in a merge of
    shards with their own outdirs as much as in the report that wrote it."""
    reports = [
        {
            "outdir": {"path": f"runs/{name}", "scope": "repo"},
            "plots": [{"path": None}],
            "corners": [
                {"passes": [{"raw": f"{name}/ac_pass_0.raw"}, {"raw": None}]},
            ],
        }
        for name in ("tt", "ss")
    ]

    sim_artifact_paths.align_shard_outdirs(reports)

    assert [r["corners"][0]["passes"] for r in reports] == [
        [{"raw": "runs/tt/tt/ac_pass_0.raw"}, {"raw": None}],
        [{"raw": "runs/ss/ss/ac_pass_0.raw"}, {"raw": None}],
    ]
    assert [report["plots"] for report in reports] == [[{"path": None}]] * 2


@pytest.mark.parametrize("inside", [True, False], ids=["inside-checkout", "outside"])
def test_a_warnings_unquoted_path_with_spaces_is_rewritten_whole(tmp_path, inside):
    """The foreign-PDK warning quotes a staged include's ``source_path`` with
    no delimiter, so the structured field says where the path ends."""
    checkout = tmp_path / "chip"
    (checkout / ".git").mkdir(parents=True)
    root = checkout if inside else tmp_path
    source = str(root / "Other PDK" / "libs.tech" / "design.ngspice")
    report = {
        "dry_run": True,
        "staged_includes": [{"name": "design.ngspice", "source_path": source}],
        "warnings": [f"another PDK tree, {source}, which is neither"],
    }

    portable = sim_portable.portable_report(
        report, enabled=True, request=str(checkout / "request.json")
    )

    named = "Other PDK/libs.tech/design.ngspice" if inside else "design.ngspice"
    assert portable["warnings"] == [f"another PDK tree, {named}, which is neither"]
    assert portable["staged_includes"][0]["source_path"] == named

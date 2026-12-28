"""Recovery of a multi-top ``klt pex`` run collects only its own selection
(issue #11583): the ``--top`` list a re-run reports is the one it simulates.

Two ways a ``pass`` could be reported for another selection: the default
``-o`` is shared by runs with separate ``--outdir`` locks, and a bare
``--attach`` rebuilds its request from the manifest, over what was typed.
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from klayout_tools import pex as pex_module
from klayout_tools.cli import main
from klayout_tools.pex import run_pex
from test_pex import (
    _async_inputs,
    _cli_submit,
    _fake_async_sim,
    resistor_layout,  # noqa: F401 -- pytest fixture
)
from test_pex_multi_top_recovery import (
    FLIPPED,
    MISMATCH,
    TOPS,
    _Fleet,
    _fleet_request,
    _top_flags,
    two_top_layout,  # noqa: F401 -- pytest fixture
)


def _during_the_schematic_leg(monkeypatch, action):
    """Run ``action`` once, after the next schematic leg returns: the window
    in which a concurrent run can rewrite a shared file the extracted leg has
    not read yet."""
    real_run_sim = pex_module.run_sim
    pending = [action]

    def run_sim(request_path, **kwargs):
        report = real_run_sim(request_path, **kwargs)
        side = os.path.basename(kwargs["artifacts_dir"])
        if side == "schematic" and pending:
            pending.pop()()
        return report

    monkeypatch.setattr(pex_module, "run_sim", run_sim)


@pytest.mark.parametrize("lose", [set(), {4}], ids=["complete", "partial"])
def test_resume_is_not_fed_by_a_concurrent_run_sharing_the_default_output(
    tmp_path,
    two_top_layout,  # noqa: F811
    monkeypatch,
    lose,
):
    """No ``-o``: both outdirs publish ``<layout>.spice``. A run of the
    recorded list, started while a ``--resume`` of another list is in its
    schematic leg, rewrites that file back to the recorded bytes. The resume
    must still simulate (and fingerprint) its own netlist, and be refused."""
    # A checkout, so the report's `netlist` path says which file it names.
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    fleet = _Fleet(monkeypatch)
    request = _fleet_request(tmp_path)
    common = dict(backend="batch", hosts=2)
    outdir = str(tmp_path / "art")
    fleet.lose = lose
    first = run_pex(
        two_top_layout,
        [request],
        "sky130",
        top=TOPS,
        artifacts_dir=outdir,
        **common,
    )
    assert bool(first["unfinished"]) is bool(lose)
    fleet.lose = set()
    seen: dict = {}

    def concurrent_run():
        before = fleet.launches()
        other = run_pex(
            two_top_layout,
            [request],
            "sky130",
            top=TOPS,
            artifacts_dir=str(tmp_path / "other"),
            **common,
        )
        seen["sha"] = other["extraction"]["netlist_sha256"]
        seen["launches"] = fleet.launches() - before

    _during_the_schematic_leg(monkeypatch, concurrent_run)
    launches = fleet.launches()

    second = run_pex(
        two_top_layout,
        [request],
        "sky130",
        top=FLIPPED,
        artifacts_dir=outdir,
        resume=True,
        **common,
    )

    assert seen["sha"] == first["extraction"]["netlist_sha256"]
    assert second["extraction"]["netlist_sha256"] != seen["sha"]
    failure = second["backend_failure"]
    assert failure["side"] == "extracted" and failure["code"] == MISMATCH
    assert second["status"] == "error"
    assert all(row["extracted_value"] is None for row in second["delta"])
    assert fleet.launches() == launches + seen["launches"]
    # The report still names the published `-o`, not the run's own copy.
    assert second["netlist"] == {"path": "two_tops.spice", "scope": "repo"}


def _submit(tmp_path, layout, tops, capsys):
    """``--submit-only`` a sharded run of ``tops`` through the CLI; the
    manifest path."""
    args = [
        "pex",
        layout,
        _fleet_request(tmp_path),
        "--deck",
        "sky130",
        *_top_flags(tops),
        "-o",
        str(tmp_path / "combined.spice"),
        "--outdir",
        str(tmp_path / "art"),
        "--backend",
        "batch",
        "--hosts",
        "2",
        "--submit-only",
        "--format",
        "json",
    ]
    assert main(args) == 0
    return json.loads(capsys.readouterr().out)["manifest_path"]


def _shard_maps(tmp_path):
    return sorted((tmp_path / "art").rglob("batch-shards.json"))


@pytest.mark.parametrize(
    "typed", [FLIPPED, ["RESA"], [*TOPS, "RESA"]], ids=["order", "subset", "extra"]
)
@pytest.mark.parametrize("retry", [[], TOPS], ids=["bare", "same-list"])
def test_short_attach_with_another_top_list_is_refused_and_keeps_the_jobs(
    tmp_path,
    two_top_layout,  # noqa: F811
    monkeypatch,
    capsys,
    typed,
    retry,
):
    """``--attach MANIFEST --top ...`` with no layout takes the request from
    the manifest, but a typed ``--top`` list is checked against the submitted
    one, in order, before any leg is collected."""
    _Fleet(monkeypatch)
    manifest = _submit(tmp_path, two_top_layout, TOPS, capsys)
    maps = _shard_maps(tmp_path)
    assert len(maps) == 2
    attach = ["pex", "--attach", manifest, "--format", "json"]

    assert main([*attach, *_top_flags(typed)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == MISMATCH
    assert _shard_maps(tmp_path) == maps

    assert main([*attach, *_top_flags(retry)]) == 0
    collected = json.loads(capsys.readouterr().out)
    assert collected["status"] == "pass"
    assert [entry["top"] for entry in collected["tops"]] == TOPS


@pytest.mark.parametrize(("typed", "code"), [("RES", 0), ("ABSENT", 1)])
def test_short_attach_keeps_a_typed_top_when_the_submit_recorded_none(
    tmp_path,
    resistor_layout,  # noqa: F811
    monkeypatch,
    capsys,
    typed,
    code,
):
    """A submit without ``--top`` records none to compare with, so the typed
    cell is extracted (and judged by the netlist hash), not discarded."""
    _fake_async_sim(monkeypatch, [])
    assert _cli_submit(tmp_path, resistor_layout, _async_inputs(tmp_path)) == 0
    manifest = json.loads(capsys.readouterr().out)["manifest_path"]
    attach = ["pex", "--attach", manifest, "--top", typed, "--format", "json"]

    assert main(attach) == code

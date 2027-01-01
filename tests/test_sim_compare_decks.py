"""Compare kept corner decks across collecting checkouts (#12435)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
    _write_request,
)
from test_sim_batch_kept_artifacts import _deck, _job_outputs

CORNER = "tt_1.800_27"


def _compare(left, right, *extra):
    return main(
        ["sim", "--compare-decks", str(left), str(right), "--corner", CORNER, *extra]
    )


def test_attach_same_finished_job_from_two_checkouts(tmp_path, monkeypatch, capsys):
    body = '.include "dut.spice"\n'
    dut = "R1 a b 1k\n"
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = _job_outputs(log=True)
    worker = json.loads(runner.outputs["report.json"])
    worker["environment"]["netlist_closure"] = [
        {"sha256": hashlib.sha256(text.encode()).hexdigest()} for text in (body, dut)
    ]
    runner.outputs["report.json"] = json.dumps(worker)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    request = _batch_request(
        tmp_path, netlist="bench/tb.spice", options={"keep_artifacts": True}
    )

    def collect(root):
        (root / ".git").mkdir(parents=True)
        bench = root / "bench"
        bench.mkdir()
        (bench / "dut.spice").write_text(dut)
        netlist = bench / "tb.spice"
        netlist.write_text(body)
        path = _write_request(root, request)
        out = root / "kept"
        # No limits in this request, so the sweep is not_checked.
        assert main(["sim", str(path), "--attach", "job-1", "-o", str(out)]) == 4
        report = out / "report.json"
        data = json.loads(report.read_text())
        assert data["environment"]["remote"]["netlist_closure_verified_by"] == "worker"
        corner = data["corners"][0]
        deck = Path(corner["artifacts"]["deck"])
        assert deck.read_text() == _deck(
            f'"{netlist}"' if " " in str(netlist) else str(netlist)
        )
        return report, deck

    left, a = collect(tmp_path / "A")
    right, b = collect(tmp_path / "B checkout")
    assert a.read_bytes() != b.read_bytes()
    before = a.read_bytes(), b.read_bytes()
    capsys.readouterr()
    assert _compare(left, right, "--format", "json") == 0
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": 1,
        "mode": "compare_decks",
        "corner_id": CORNER,
        "status": "match",
        "deck": "checkout_path_only",
        "inputs_match": True,
    }
    assert (a.read_bytes(), b.read_bytes()) == before
    assert len(runner.argvs_matching("outputs/", "--recursive")) == 2
    assert not runner.argvs_matching("launch", "--apply")


def _kept(root):
    """A --portable-paths report with its deck relative to a named outdir."""
    (root / ".git").mkdir(parents=True)
    out = root / "kept"
    out.mkdir()
    deck = out / "corner.cir"
    deck.write_text(_deck(f'"{root}/bench/tb.spice"'))
    report = root / "report.json"
    report.write_text(
        json.dumps(
            {
                "outdir": {"path": "kept", "scope": "repo"},
                "corners": [{"corner_id": CORNER, "artifacts": {"deck": deck.name}}],
                "environment": {
                    "netlist_sha256": "a" * 64,
                    "netlist_closure": [
                        {"path": "bench/tb.spice", "scope": "repo", "sha256": "a" * 64},
                        {
                            "path": "bench/dut.spice",
                            "scope": "repo",
                            "sha256": "b" * 64,
                        },
                    ],
                },
            }
        )
    )
    return report, deck


@pytest.mark.parametrize(
    ("original", "changed"),
    [
        (".temp 27", ".temp 85"),
        (".include", "* .include"),
        ("bench/tb.spice", "other/tb.spice"),
        ("/pdk/", "/another-pdk/"),
    ],
)
def test_a_change_beyond_the_checkout_is_different(tmp_path, capsys, original, changed):
    left, _ = _kept(tmp_path / "A")
    right, deck = _kept(tmp_path / "B")
    deck.write_text(deck.read_text().replace(original, changed))
    assert _compare(left, right) == 3
    assert (
        capsys.readouterr().out == "different (deck differs, recorded inputs match)\n"
    )


@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("index", [0, 1], ids=["netlist", "nested-include"])
def test_same_filename_different_digest(tmp_path, capsys, portable, index):
    left, a = _kept(tmp_path / "A")
    right, b = _kept(tmp_path / "B")
    if portable:
        for deck in (a, b):
            deck.write_text(_deck("$REQUEST_DIR/netlist.cir"))
    before = a.read_bytes(), b.read_bytes()
    # The default MCP invocation includes this local-only pin.
    assert _compare(left, right, "--backend", "local") == 0
    capsys.readouterr()
    report = json.loads(right.read_text())
    report["environment"]["netlist_closure"][index]["sha256"] = "c" * 64
    if index == 0:
        report["environment"]["netlist_sha256"] = "c" * 64
    right.write_text(json.dumps(report))
    assert _compare(left, right, "--format", "json") == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "different"
    assert result["deck"] == ("identical" if portable else "checkout_path_only")
    assert not result["inputs_match"]
    assert (a.read_bytes(), b.read_bytes()) == before


def test_compare_worker_digests_for_the_selected_shard(tmp_path, capsys):
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    for path, digest in [(left, "a" * 64), (right, "b" * 64)]:
        report = json.loads(path.read_text())
        report["corners"][0]["job_id"] = "job-2"
        report["environment"]["remote"] = {
            "fleet": [None, {"job_id": "job-2", "runner_models_lib_sha256": digest}]
        }
        path.write_text(json.dumps(report))
    assert _compare(left, right) == 3
    assert "recorded inputs differ" in capsys.readouterr().out


@pytest.mark.parametrize(
    "missing", ["deck", "path", "closure", "digest", "top", "corner"]
)
def test_incomplete_evidence_is_never_a_match(tmp_path, capsys, missing):
    report, _ = _kept(tmp_path / "A")
    data = json.loads(report.read_text())
    if missing == "deck":
        data["corners"][0]["artifacts"]["deck"] = "gone.cir"
    elif missing == "path":
        data["corners"][0]["artifacts"]["deck"] = None
    elif missing == "closure":
        del data["environment"]["netlist_closure"]
    elif missing == "digest":
        data["environment"]["netlist_closure"][1]["sha256"] = None
    elif missing == "top":
        data["environment"]["netlist_sha256"] = "b" * 64
    else:
        data["corners"] = []
    report.write_text(json.dumps(data))
    assert _compare(report, report, "--format", "json") == 1
    assert json.loads(capsys.readouterr().err)["error"]["command"] == "sim"


@pytest.mark.parametrize(
    "extra",
    [
        [],
        ["--corner", "a", "--corner", "b"],
        ["--corner", CORNER, "--attach", "job-1"],
        ["--corner", CORNER, "--backend", "batch"],
        ["--corner", CORNER, "request.json"],
    ],
)
def test_comparison_requires_one_corner_and_no_other_mode(extra, capsys):
    assert main(["sim", "--compare-decks", "a", "b", *extra]) == 2
    assert "--compare-decks" in capsys.readouterr().err

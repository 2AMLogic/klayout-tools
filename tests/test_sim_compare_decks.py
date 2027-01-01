"""Compare kept corner decks across collecting checkouts (#12435)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import test_sim_batch_resume_models_lib as resumed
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


def _compare(left, right, *extra, corner=CORNER):
    return main(
        ["sim", "--compare-decks", str(left), str(right), "--corner", corner, *extra]
    )


def _edit(report, change):
    data = json.loads(report.read_text())
    change(data)
    report.write_text(json.dumps(data))


@pytest.mark.parametrize(
    ("param_file", "alias"), [(False, False), (True, False), (True, True)]
)
def test_attach_same_finished_job_from_two_checkouts(
    tmp_path, monkeypatch, capsys, param_file, alias
):
    # The generator writes the models.param_file include ahead of the netlist.
    lead = ".include /pdk/design.ngspice\n" if param_file else ""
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
    runner.outputs["artifacts/tt_1.800_27/corner.cir"] = lead + _deck()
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
        assert deck.read_text() == lead + _deck(
            f'"{netlist}"' if " " in str(netlist) else str(netlist)
        )
        return report, deck

    left, a = collect(tmp_path / "A")
    checkout = tmp_path / "B checkout"
    if alias:
        checkout.mkdir()
        link = tmp_path / "B alias"
        link.symlink_to(checkout, target_is_directory=True)
        checkout = link
    right, b = collect(checkout)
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
    if alias:
        assert _compare(left, right.resolve()) == 0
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
        # ngspice rejects an argument whose quote never closes.
        ('tb.spice"', "tb.spiceX"),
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


def test_only_the_checkout_root_can_be_aliased(tmp_path):
    left, _ = _kept(tmp_path / "A")
    root = tmp_path / "B"
    right, deck = _kept(root)
    (root / "bench").mkdir()
    (root / "bench/tb.spice").touch()
    (root / "alias").symlink_to(root / "bench", target_is_directory=True)
    deck.write_text(_deck(f'"{root}/alias/tb.spice"'))
    assert _compare(left, right) == 3
    deck.write_text(_deck(f'"{root}/bench/../bench/tb.spice"'))
    assert _compare(left, right) == 3
    for other in (tmp_path / "missing", tmp_path):
        deck.write_text(_deck(f'"{other}/bench/tb.spice"'))
        assert _compare(left, right) == 3


def test_an_external_netlist_has_no_checkout_prefix_to_ignore(tmp_path):
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    for report in (left, right):
        _edit(
            report,
            lambda d: d["environment"]["netlist_closure"][0].update(
                scope="external", path=None
            ),
        )
    assert _compare(left, right) == 3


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


LIB, OTHER_LIB, CHANGED = "1" * 64, "2" * 64, "9" * 64


def _closure(digest, *, index=0, section="tt"):
    return {
        "library": f"corner_section_libs[{index}]",
        "name": "x.lib",
        "section": section,
        "files": {"x.lib": LIB, "devices.lib": digest},
    }


def _with_models(data, *, split=False):
    """Add a job that loaded one per-section library and one OSDI object. The
    unsplit job also ran a corner that used another library."""
    corner, env = data["corners"][0], data["environment"]
    corner.update(
        job_id="job-1",
        process="typ",
        process_sections=["tt"],
        process_section_lib_sha256=[LIB],
    )
    env["models_param_file_sha256"] = "3" * 64
    env["osdi_preload_runner_resolved"] = [{"entry": "$PDK_ROOT/m.osdi", "index": 0}]
    used = {"name": "x.lib", "sha256": LIB}
    other = {"name": "y.lib", "sha256": OTHER_LIB}
    job = {
        "job_id": "job-1",
        "runner_corner_section_libs": [used] if split else [other, used],
        "runner_model_library_closure": [[_closure("4" * 64)]]
        if split
        else [
            [_closure(OTHER_LIB, section="ff")],
            [_closure("4" * 64, index=1)],
        ],
        "runner_osdi_preload": [{"name": "m.osdi", "sha256": "5" * 64}],
    }
    env["remote"] = {"fleet": [None, job]} if split else job


def _change_nested(data):
    job = data["environment"]["remote"]
    job["runner_model_library_closure"][1][0]["files"]["devices.lib"] = CHANGED


def _change_section_lib(data):
    data["environment"]["remote"]["runner_corner_section_libs"][1]["sha256"] = CHANGED


@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        _change_nested,
        _change_section_lib,
        lambda d: d["corners"][0].update(process_section_lib_sha256=[CHANGED]),
        lambda d: d["environment"].update(models_param_file_sha256=CHANGED),
        lambda d: d["environment"]["remote"]["runner_osdi_preload"][0].update(
            sha256=CHANGED
        ),
    ],
    ids=["nested", "section-lib", "corner-section-lib", "param-file", "osdi"],
)
def test_a_changed_model_input_is_different(tmp_path, capsys, portable, change):
    left, a = _kept(tmp_path / "A")
    right, b = _kept(tmp_path / "B")
    for report, deck in ((left, a), (right, b)):
        _edit(report, _with_models)
        if portable:
            deck.write_text(_deck("$REQUEST_DIR/netlist.cir"))
    assert _compare(left, right) == 0
    _edit(right, change)
    assert _compare(left, right) == 3
    assert "recorded inputs differ" in capsys.readouterr().out


def test_models_of_other_corners_do_not_count(tmp_path):
    """One job ran every corner. The other report's shard ran only this one."""
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    _edit(left, _with_models)
    _edit(right, lambda data: _with_models(data, split=True))
    assert _compare(left, right) == 0


def test_a_worker_resolved_include_takes_the_digest_of_this_corners_job(tmp_path):
    """The shards disagree, so the report's joined ``runner_sha256`` is null."""
    target = {"target": "$PDK_ROOT/cells.spice", "sha256": None}

    def sharded(digest):
        def change(data):
            env = data["environment"]
            env["netlist_closure"].append({**target, "runner_sha256": None})
            env["remote"] = {
                "fleet": [
                    {
                        "job_id": job_id,
                        "runner_netlist_closure": [{**target, "runner_sha256": value}],
                    }
                    for job_id, value in (("job-1", "6" * 64), ("job-2", digest))
                ]
            }
            data["corners"][0]["job_id"] = "job-2"

        return change

    left, _ = _kept(tmp_path / "A")
    same, _ = _kept(tmp_path / "B")
    changed, _ = _kept(tmp_path / "C")
    unknown, _ = _kept(tmp_path / "D")
    for report, digest in (
        (left, LIB),
        (same, LIB),
        (changed, CHANGED),
        (unknown, None),
    ):
        _edit(report, sharded(digest))
    assert _compare(left, same) == 0
    assert _compare(left, changed) == 3
    assert _compare(left, unknown) == 1


def _resumed(root, monkeypatch, first_library, *, hosts):
    """A run cut off after its first shard, then finished under one library."""
    (root / ".git").mkdir(parents=True)
    monkeypatch.setattr(resumed, "_OLD", first_library)
    run, image, _, _ = resumed._cut_off_run(
        root, monkeypatch, models=resumed._FORMS["pdk_relative"]
    )
    image["sha"] = resumed._NEW
    data = run(hosts=hosts)
    netlist = root / data["environment"]["netlist_closure"][0]["path"]
    for index, corner in enumerate(data["corners"]):
        deck = root / f"{index}.cir"
        deck.write_text(_deck(str(netlist)))
        corner["artifacts"] = {"deck": str(deck)}
    report = root / "report.json"
    report.write_text(json.dumps(data))
    return report


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize("hosts", [1, 2])
def test_a_reused_corner_is_compared_by_the_job_that_ran_it(
    tmp_path, monkeypatch, capsys, hosts
):
    reused, fresh = resumed._IDS[0], resumed._IDS[2]
    left = _resumed(tmp_path / "A", monkeypatch, LIB, hosts=hosts)
    same = _resumed(tmp_path / "B", monkeypatch, LIB, hosts=hosts)
    right = _resumed(tmp_path / "C", monkeypatch, OTHER_LIB, hosts=hosts)
    assert _compare(left, same, corner=reused) == 0
    assert _compare(left, right, corner=fresh) == 0
    capsys.readouterr()
    assert _compare(left, right, corner=reused) == 3
    assert "recorded inputs differ" in capsys.readouterr().out

    def forget_jobs(data):
        remote = data["environment"]["remote"]
        remote.pop("fleet", None)
        remote["job_id"] = "job-of-the-last-round"
        remote["run"] = {"jobs": [{"job_id": "job-1", "record_status": "unknown"}]}

    # Without the earlier job's record, its library is still in `resume`.
    for report in (left, same, right):
        _edit(report, forget_jobs)
    assert _compare(left, same, corner=reused) == 0
    assert _compare(left, right, corner=reused) == 3
    _edit(right, lambda d: d["environment"]["resume"].pop("models_lib_reuse"))
    assert _compare(left, right, corner=reused) == 1
    assert "no record of the batch job" in capsys.readouterr().err


def test_an_unattributed_corner_needs_an_unambiguous_job(tmp_path, capsys):
    """Reports written before corners named their job."""
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    for report, digest in ((left, LIB), (right, CHANGED)):
        job = {"job_id": "job-1", "runner_models_lib_sha256": digest}
        _edit(report, lambda d, job=job: d["environment"].update(remote=job))
    assert _compare(left, right) == 3
    _edit(right, lambda d: d["environment"].update(resume={"resumed_corners": 1}))
    assert _compare(left, right) == 1
    assert "cannot tell which batch job" in capsys.readouterr().err


@pytest.mark.parametrize("outdir", [{"path": None, "scope": "external"}, None])
def test_a_deck_without_a_recorded_base_is_not_guessed(tmp_path, capsys, outdir):
    """Another run's deck sits at the same name beside the report."""
    left, deck = _kept(tmp_path / "A")
    beside = left.parent / deck.name
    beside.write_text(deck.read_text())
    right = left.parent / "B.json"
    right.write_text(left.read_text())
    _edit(right, lambda data: data.update(outdir=outdir))
    assert _compare(left, right) == 1
    assert "cannot locate the deck" in capsys.readouterr().err


def test_two_reports_cannot_share_one_deck_file(tmp_path, capsys):
    """The second collection into an output directory replaced the first's deck."""
    left, _ = _kept(tmp_path / "A")
    right = left.parent / "B.json"
    right.write_text(left.read_text())
    assert _compare(left, right) == 1
    assert "name the same deck file" in capsys.readouterr().err


@pytest.mark.parametrize("preload", [5, {"name": "m.osdi", "sha256": LIB}])
def test_malformed_worker_osdi_digests_are_unusable(tmp_path, capsys, preload):
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")

    def change(data):
        _with_models(data)
        data["environment"]["remote"]["runner_osdi_preload"] = preload

    for report in (left, right):
        _edit(report, change)
    assert _compare(left, right, "--format", "json") == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "no worker digest for options.osdi_preload[0]" in error["message"]


@pytest.mark.parametrize(
    "missing",
    ["deck", "path", "environment", "closure", "digest", "top", "osdi", "corner"],
)
def test_incomplete_evidence_is_never_a_match(tmp_path, capsys, missing):
    intact, _ = _kept(tmp_path / "A")
    report, _ = _kept(tmp_path / "B")
    data = json.loads(report.read_text())
    if missing == "deck":
        data["corners"][0]["artifacts"]["deck"] = "gone.cir"
    elif missing == "path":
        data["corners"][0]["artifacts"]["deck"] = None
    elif missing == "environment":
        del data["environment"]
    elif missing == "osdi":
        entry = {"entry": "$PDK_ROOT/m.osdi", "index": 0, "sha256": None}
        data["environment"]["osdi_preload_runner_resolved"] = [entry]
    elif missing == "closure":
        del data["environment"]["netlist_closure"]
    elif missing == "digest":
        data["environment"]["netlist_closure"][1]["sha256"] = None
    elif missing == "top":
        data["environment"]["netlist_sha256"] = "b" * 64
    else:
        data["corners"] = []
    report.write_text(json.dumps(data))
    assert _compare(intact, report, "--format", "json") == 1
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

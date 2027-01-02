"""``klt sim --attach <job id>`` from a host that does not hold a staged
corner section library (issue #12558): the job ran on its own uploaded copy,
so it is collected with the unchanged request, and what this host could not
read is reported as unverified. No fleet call is made."""

# ruff: noqa: F811  (fixture imported from a sibling test module)

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch_attach_staged as attach_staged
from klayout_tools.cli import main
from test_sim_batch import _batch_request, _write_body, _write_request
from test_sim_batch_find_completed import store  # noqa: F401 -- fixture
from test_sim_batch_staged_models import _staged_capture

_LIBRARY = ".lib tt\n.param foo=1\n.endl tt\n"
_FIELD = "corners.process[0].sections[0].lib"
_NOT_FOUND = "corner section library not found"


def _corners(*libraries: Path) -> dict:
    sections = [{"lib": str(lib), "section": "tt"} for lib in libraries]
    return {"process": [{"name": "p", "sections": sections}]}


def _write(directory: Path, corners: dict, **overrides) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    _write_body(directory)
    request = _batch_request(
        directory,
        models={},
        corners=corners,
        options={"stage_model_inputs": True},
    )
    request.update(overrides)
    return str(_write_request(directory, request))


def _job(store, job_id: str, name: str) -> str:
    return f"jobs/{job_id}/{name}"


def _archived(store, job_id: str) -> dict:
    return json.loads(store.objects[_job(store, job_id, "inputs/request.json")])


def _reads_of(store, needle: str) -> list[list[str]]:
    return [argv for argv in store.calls if needle in " ".join(argv)]


@pytest.fixture
def elsewhere(tmp_path, store):
    """A finished job submitted from checkout A, and checkout B holding the
    unchanged request and deck. ``strand()`` takes A's library out of reach."""
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    library = a / "extra.lib"
    library.write_text(_LIBRARY)
    corners = _corners(library)
    submitted = _write(a, corners)
    receipt_dir = tmp_path / "first"
    job_id = sim.run_sim(submitted, submit_only=True, artifacts_dir=str(receipt_dir))[
        "job_id"
    ]
    points = sim.expand_corners(corners, [])
    store.finish(job_id, points, version="0.10.0")
    b.mkdir()
    shutil.copy(a / "request.json", b / "request.json")
    shutil.copy(a / "body.spice", b / "body.spice")

    def strand() -> None:
        library.rename(tmp_path / "out-of-reach.lib")
        store.calls.clear()

    return SimpleNamespace(
        a=a,
        b=b,
        job_id=job_id,
        library=library,
        points=points,
        receipt_dir=receipt_dir,
        request=str(b / "request.json"),
        strand=strand,
        submitted=submitted,
    )


def _attach(case, outdir: Path, **kwargs) -> dict:
    return sim.run_sim(
        case.request,
        backend="batch",
        attach_job_id=case.job_id,
        artifacts_dir=str(outdir),
        **kwargs,
    )


def _warning(report: dict) -> dict:
    (entry,) = [
        d for d in report["diagnostics"] if d["code"] == attach_staged.UNVERIFIED_CODE
    ]
    return entry


# --------------------------------------------------------------------------- #
# Collection with the unchanged request
# --------------------------------------------------------------------------- #


def test_the_archived_job_staged_its_own_copy_of_the_library(store, elsewhere):
    """What the collection relies on: the submit uploaded the library and
    rewrote the worker request to name that copy."""
    archived = _archived(store, elsewhere.job_id)

    assert archived["_staged_model_inputs"] is True
    assert archived["corners"]["process"][0]["sections"][0]["lib"] == "extra.lib"
    assert store.objects[_job(store, elsewhere.job_id, "inputs/extra.lib")] == _LIBRARY


def test_attach_collects_the_job_without_the_submitters_library(
    tmp_path, store, elsewhere
):
    control = _attach(elsewhere, tmp_path / "control")
    before = Path(elsewhere.request).read_bytes()
    elsewhere.strand()

    report = _attach(elsewhere, tmp_path / "fresh")

    # The same job, corner and result as with the library present.
    assert report["environment"]["remote"]["job_id"] == elsewhere.job_id
    assert report["corners"] == control["corners"]
    assert [corner["corner_id"] for corner in report["corners"]] == [
        point.corner_id for point in elsewhere.points
    ]
    assert [corner["job_id"] for corner in report["corners"]] == [elsewhere.job_id]
    for key in ("status", "corner_count", "passed", "failed", "errored"):
        assert report[key] == control[key]
    # The request is the archived one, and this host holds no copy of the library.
    assert Path(elsewhere.request).read_bytes() == before
    assert not elsewhere.library.exists()
    assert sorted(path.name for path in elsewhere.b.iterdir()) == [
        "body.spice",
        "request.json",
    ]
    # Nothing is uploaded or launched, and the store is not changed.
    assert store.writes() == []
    assert not _reads_of(store, "launch")


def test_attach_reads_the_jobs_archived_request_before_any_output(
    tmp_path, store, elsewhere
):
    elsewhere.strand()

    _attach(elsewhere, tmp_path / "fresh")

    joined = [" ".join(argv) for argv in store.calls]
    archived = [i for i, call in enumerate(joined) if "inputs/request.json" in call]
    outputs = [i for i, call in enumerate(joined) if "/outputs/" in call]
    assert archived and outputs and max(archived) < min(outputs)


def test_an_attach_with_the_library_present_reads_no_archived_request(
    tmp_path, store, elsewhere
):
    store.calls.clear()

    report = _attach(elsewhere, tmp_path / "control")

    assert not _reads_of(store, "inputs/request.json")
    assert attach_staged.UNVERIFIED_KEY not in report["environment"]
    (staged,) = report["environment"]["staged_model_inputs"]
    assert staged["field"] == _FIELD
    assert staged["sha256"] == hashlib.sha256(_LIBRARY.encode()).hexdigest()


# --------------------------------------------------------------------------- #
# What the report claims
# --------------------------------------------------------------------------- #


def test_the_missing_library_is_reported_unverified_not_observed(
    tmp_path, store, elsewhere
):
    elsewhere.strand()

    environment = _attach(elsewhere, tmp_path / "fresh")["environment"]

    assert environment[attach_staged.UNVERIFIED_KEY] == [
        {
            "field": _FIELD,
            "kind": "library",
            "name": "extra.lib",
            "local": "not_found",
            "sha256": None,
            "job_staged_name": "extra.lib",
            "job_evidence": "archived_request",
        }
    ]
    # No client digest of a file this host never read.
    assert "staged_model_inputs" not in environment
    (resolved,) = environment["corner_section_libs"]
    assert resolved["name"] == "extra.lib"
    assert resolved["sha256"] is None


def test_a_caller_asserted_pdk_revision_is_still_echoed(tmp_path, store, elsewhere):
    """It is the caller's statement, not a reading of any file on this host."""
    document = json.loads(Path(elsewhere.request).read_text())
    document["options"]["pdk_revision"] = "abc123"
    Path(elsewhere.request).write_text(json.dumps(document))
    control = _attach(elsewhere, tmp_path / "control")["environment"]
    elsewhere.strand()

    environment = _attach(elsewhere, tmp_path / "fresh")["environment"]

    assert environment["pdk_revision_asserted"] == control["pdk_revision_asserted"]
    assert environment["pdk_revision_asserted"]["value"] == "abc123"


def test_the_report_warns_which_inputs_went_unverified(tmp_path, store, elsewhere):
    elsewhere.strand()

    warning = _warning(_attach(elsewhere, tmp_path / "fresh"))

    assert warning["severity"] == "warning"
    assert _FIELD in warning["message"]
    assert "archived request records a staged copy" in warning["message"]
    assert "No local digest" in warning["message"]


def _add_worker_evidence(store, case) -> str:
    """The worker's own capture of the staged library, and its report's
    digests of the staged deck and library, as a runner leaves them."""
    digest = hashlib.sha256(_LIBRARY.encode()).hexdigest()
    deck = store.objects[_job(store, case.job_id, "inputs/netlist.cir")]
    report_key = _job(store, case.job_id, "outputs/report.json")
    report = json.loads(store.objects[report_key])
    report["environment"]["netlist_sha256"] = hashlib.sha256(deck.encode()).hexdigest()
    report["environment"]["corner_section_libs"] = [
        {"name": "extra.lib", "path": "extra.lib", "scope": "repo", "sha256": digest}
    ]
    store.objects[report_key] = json.dumps(report)
    store.objects[_job(store, case.job_id, "outputs/worker_environment.json")] = (
        _staged_capture([{"name": "extra.lib", "sha256": digest}])
    )
    return digest


def test_worker_model_evidence_is_kept_and_not_read_as_a_match(
    tmp_path, store, elsewhere
):
    digest = _add_worker_evidence(store, elsewhere)
    control = _attach(elsewhere, tmp_path / "control")["environment"]["remote"]
    elsewhere.strand()

    environment = _attach(elsewhere, tmp_path / "fresh")["environment"]

    remote = environment["remote"]
    worker = remote["worker_environment"]
    # The worker's observations are all still there, under the worker's keys.
    assert worker["model_inputs"] == [{"name": "extra.lib", "sha256": digest}]
    assert worker["pdk"]["models_staged"] is True
    assert remote["runner_model_inputs"] == control["runner_model_inputs"]
    assert remote["runner_corner_section_libs"] == [
        {"name": "extra.lib", "sha256": digest}
    ]
    # With the library present the same evidence is a match; without it,
    # nothing local stands on the client side of either comparison.
    assert control["worker_environment"]["pdk_stamp_comparison"]["status"] == "match"
    comparison = worker["pdk_stamp_comparison"]
    assert comparison["basis"] == "staged_model_inputs"
    assert comparison["status"] == "not_comparable"
    assert comparison["reason"] == "client_staged_inputs_unavailable"
    assert remote["corner_section_libs_comparison"]["status"] == "not_comparable"
    assert environment["corner_section_libs"][0]["sha256"] is None
    assert digest not in json.dumps(
        {k: v for k, v in environment.items() if k != "remote"}
    )


def test_one_absent_library_among_present_ones(tmp_path, store):
    a = tmp_path / "A"
    a.mkdir()
    kept, lost = a / "kept.lib", a / "lost.lib"
    kept.write_text(_LIBRARY)
    lost.write_text(_LIBRARY.replace("foo=1", "bar=2").replace("tt", "ss"))
    corners = {
        "process": [
            {
                "name": "p",
                "sections": [
                    {"lib": str(kept), "section": "tt"},
                    {"lib": str(lost), "section": "ss"},
                ],
            }
        ]
    }
    path = _write(a, corners)
    job_id = sim.run_sim(path, submit_only=True, artifacts_dir=str(tmp_path / "first"))[
        "job_id"
    ]
    store.finish(job_id, sim.expand_corners(corners, []), version="0.10.0")
    lost.unlink()

    environment = sim.run_sim(
        path, backend="batch", attach_job_id=job_id, artifacts_dir=str(tmp_path / "o")
    )["environment"]

    (entry,) = environment[attach_staged.UNVERIFIED_KEY]
    assert entry["field"] == "corners.process[0].sections[1].lib"
    assert entry["job_staged_name"] == "lost.lib"
    # The closure cannot be staged without every root, so none of it is claimed.
    assert "staged_model_inputs" not in environment
    by_name = {lib["name"]: lib["sha256"] for lib in environment["corner_section_libs"]}
    assert by_name["lost.lib"] is None
    assert by_name["kept.lib"] == hashlib.sha256(_LIBRARY.encode()).hexdigest()


@pytest.mark.parametrize("lost, active", [(False, True), (True, None)])
def test_an_unread_library_leaves_the_cmos5l_gate_undetermined(
    tmp_path, store, monkeypatch, lost, active
):
    """The remaining deck's ``mm_ok`` default says nothing about the one this
    host cannot read (issue #12557)."""
    # Naming a variant looks up its install, even for absolute library paths.
    pdk = tmp_path / "pdk"
    (pdk / "ihp-sg13cmos5l/libs.tech/ngspice/models").mkdir(parents=True)
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    a = tmp_path / "A"
    a.mkdir()
    process = []
    for name in ("tt", "ss"):
        section = f"mos_{name}_mismatch"
        (a / f"{name}.lib").write_text(
            f".lib {section}\n.subckt sg13_lv_nmos d g s b mm_ok=1\n"
            f"R1 d s 1k\n.ends\n.endl {section}\n"
        )
        entry = {"lib": str(a / f"{name}.lib"), "section": section}
        process.append({"name": name, "sections": [entry]})
    path = _write(
        a,
        {"process": process},
        models={"pdk": "ihp-sg13cmos5l"},
        monte_carlo={"n": 2, "seed": 1, "vary": "mismatch"},
    )
    with (a / "body.spice").open("a") as body:
        body.write("XN out vdd 0 0 sg13_lv_nmos\n")
    job_id = sim.run_sim(path, submit_only=True, artifacts_dir=str(tmp_path / "first"))[
        "job_id"
    ]
    if lost:
        (a / "ss.lib").unlink()

    plan = sim.run_sim(
        path,
        backend="batch",
        attach_job_id=job_id,
        artifacts_dir=str(tmp_path / "o"),
        dry_run=True,
    )["monte_carlo"]

    (row,) = [r for r in plan["family_mismatch"] if r["family"] == "mosfet"]
    assert row["active"] is active
    assert ("undetermined" in row["note"]) is lost


# --------------------------------------------------------------------------- #
# Dry run and the CLI
# --------------------------------------------------------------------------- #


def test_dry_run_previews_without_reading_the_job(tmp_path, store, elsewhere):
    elsewhere.strand()

    preview = _attach(elsewhere, tmp_path / "fresh", dry_run=True)

    assert preview["dry_run"] is True and preview["status"] == "valid"
    assert [unit["corner_id"] for unit in preview["units"]] == [
        point.corner_id for point in elsewhere.points
    ]
    # Nothing is read from the job, so nothing about it is claimed.
    assert store.calls == []
    assert preview["staged_files"] == []
    message = _warning(preview)["message"]
    assert _FIELD in message
    assert "a dry run does not read the job" in message
    assert "archived request records" not in message
    assert not (tmp_path / "fresh").exists()


def test_cli_attach_and_its_dry_run(tmp_path, store, elsewhere, capsys):
    elsewhere.strand()
    argv = ["sim", elsewhere.request, "--backend", "batch", "--format", "json"]
    argv += ["--attach", elsewhere.job_id, "-o", str(tmp_path / "fresh")]

    dry_exit = main([*argv, "--dry-run"])
    preview = json.loads(capsys.readouterr().out)
    dry_calls = list(store.calls)
    exit_code = main(argv)
    report = json.loads(capsys.readouterr().out)

    assert dry_exit == 0
    assert dry_calls == []
    assert _warning(preview)["code"] == attach_staged.UNVERIFIED_CODE
    # The fixture declares no measurement, so the collected run is `not_checked`.
    assert exit_code == 4
    assert report["status"] == "not_checked"
    assert report["environment"]["remote"]["job_id"] == elsewhere.job_id
    assert report["corners"][0]["status"] == "pass"
    assert store.writes() == []


def test_cli_text_summary_names_the_unverified_library(
    tmp_path, store, elsewhere, capsys
):
    elsewhere.strand()

    main(
        ["sim", elsewhere.request, "--backend", "batch", "--attach", elsewhere.job_id]
        + ["-o", str(tmp_path / "fresh")]
    )

    lines = capsys.readouterr().out.splitlines()
    assert f"model_inputs: unverified (not on this host): {_FIELD}" in lines


def test_cli_text_summary_says_nothing_when_every_input_was_read(
    tmp_path, store, elsewhere, capsys
):
    main(
        ["sim", elsewhere.submitted, "--backend", "batch", "--attach", elsewhere.job_id]
        + ["-o", str(tmp_path / "control")]
    )

    assert "model_inputs:" not in capsys.readouterr().out


def test_cli_dry_run_text_prints_the_warning(tmp_path, store, elsewhere, capsys):
    elsewhere.strand()

    main(
        ["sim", elsewhere.request, "--backend", "batch", "--attach", elsewhere.job_id]
        + ["-o", str(tmp_path / "fresh"), "--dry-run"]
    )

    printed = capsys.readouterr()
    assert "a dry run does not read the job" in printed.out + printed.err
    assert store.calls == []

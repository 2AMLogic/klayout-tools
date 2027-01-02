"""A shard may time out after it has already published completed units (#12551)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_corner_recovery as recovery
from klayout_tools.sim_batch_hints import ARTIFACT_NOT_RETAINED_CODE
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_resume_kept_paths import _Fleet

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _with_waveforms(tmp_path, monkeypatch):
    """Use real worker completion records with the listing and filters of _Fleet."""
    worker, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), backend="local"
    )
    grade = worker.grade

    def grade_with_raw(**kwargs):
        result, version = grade(**kwargs)
        raw = Path(result["artifacts"]["log"]).with_name("waveform.raw")
        raw.write_text(f"waveform for {result['corner_id']}")
        result["artifacts"]["raw"] = str(raw)
        return result, version

    worker.grade = grade_with_raw

    class Store(_Fleet):
        def job_outputs(self, job_id):
            root = worker.root / job_id / "outputs"
            return {
                path.relative_to(root).as_posix(): path.read_text()
                for path in root.rglob("*")
                if path.is_file()
            }

    store = Store()

    def transport(argv, timeout_s):
        if "list-objects-v2" in argv or (
            "--recursive" in argv and "/outputs/" in " ".join(argv)
        ):
            return store(argv, timeout_s)
        return worker(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    return worker, request, store


@pytest.mark.parametrize("damage", [None, "record", "digest", "object", "download"])
def test_timeout_harvest_reuses_only_files_with_completion_evidence(
    tmp_path, monkeypatch, damage
):
    worker, request, store = _with_waveforms(tmp_path, monkeypatch)
    out = tmp_path / "out"

    def run(**kwargs):
        return sim.run_sim(str(request), artifacts_dir=str(out), hosts=2, **kwargs)

    worker.interrupt_at = 27
    first = run()
    assert first["passed"] == 3
    corner = first["corners"][0]
    job = corner["job_id"]
    raw = Path(corner["artifacts"]["raw"])
    original = raw.read_bytes()
    name = "artifacts/" + raw.relative_to(out / job).as_posix()
    outputs = worker.root / job / "outputs"
    record = outputs / "corner-results" / (raw.parent.name + ".json")
    if damage == "record":
        record.unlink()
    elif damage == "digest":
        # Listing and local bytes still agree, but the completion record does not.
        document = json.loads(record.read_bytes())
        document["payload"]["files"][raw.name] = "0" * 64
        document["payload_sha256"] = recovery._digest(document["payload"])
        record.write_text(json.dumps(document))
    elif damage == "object":
        (outputs / name).unlink()
    elif damage == "download":
        (outputs / name).write_text("changed after grading")

    worker.interrupt_at = None
    worker.grades.clear()
    second = run(resume=True)

    assert store.listings.count(job) == 1
    assert store.fetched(job).count(name) == (2 if damage == "download" else 1)
    rerun = {c["temperature_c"] for c in worker.grades.values()}
    assert rerun == ({24, 27} if damage else {27})
    resumed = second["corners"][0]
    if damage:
        assert resumed["job_id"] != job
    else:
        assert resumed["job_id"] == job
        assert resumed["artifacts"] == corner["artifacts"]
        assert raw.read_bytes() == original
        assert resumed["diagnostics"] == corner["diagnostics"]


def test_timeout_diagnostic_reads_only_the_unfinished_units_reused_log(tmp_path):
    collected = tmp_path / "outputs"
    done = collected / "artifacts/first/ngspice.log"
    done.parent.mkdir(parents=True)
    done.write_text("already finished")
    log = tmp_path / "kept/second/ngspice.log"
    log.parent.mkdir(parents=True)
    log.write_text("Error: Could not find include file models.spice\n")

    note, cause = sb._engine_log_note(
        str(collected),
        unit_dirs={str(collected / "artifacts/second")},
        reused={Path("second/ngspice.log"): log},
    )
    assert "models.spice" in note and "already finished" not in note
    assert cause["code"] == "missing_include"


def test_a_recovered_corner_keeps_pass_files_when_it_reports_no_other(
    tmp_path, monkeypatch
):
    """The worker lost the deck and log before it recorded the corner, so its
    verified pass rawfiles are the only paths in the completion record."""
    worker, request = setup_job(tmp_path, monkeypatch, temps=(27,), backend="local")
    grade = worker.grade

    def grade_passes(**kwargs):
        result, version = grade(**kwargs)
        directory = Path(result["artifacts"]["log"]).parent
        for name in ("ngspice.log", "corner.cir"):
            (directory / name).unlink()
        result["artifacts"] = dict.fromkeys(result["artifacts"])
        result["passes"] = []
        for name in ("inj_a", "inj_b"):
            raw = directory / f"{name}.raw"
            raw.write_text(f"{name} data")
            result["passes"].append({"name": name, "status": "ok", "raw": str(raw)})
        return result, version

    worker.grade = grade_passes
    out = tmp_path / "out"

    (corner,) = sim.run_sim(str(request), artifacts_dir=str(out))["corners"]

    assert corner["status"] == "pass"
    raws = [Path(p["raw"]) for p in corner["passes"]]
    assert [raw.read_text() for raw in raws] == ["inj_a data", "inj_b data"]
    assert all(raw.is_relative_to(out) for raw in raws)
    assert ARTIFACT_NOT_RETAINED_CODE not in [d["code"] for d in corner["diagnostics"]]

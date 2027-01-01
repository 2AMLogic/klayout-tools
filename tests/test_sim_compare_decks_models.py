"""The selected corner's model evidence in saved client and worker reports."""

import json

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools.sim_batch_contract_worker import (
    WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX,
    model_inputs_closure_digest,
)
from test_sim import _write_body
from test_sim_batch_kept_artifacts import _deck
from test_sim_compare_decks import (
    CHANGED,
    CORNER,
    LIB,
    OTHER_LIB,
    _compare,
    _edit,
    _kept,
    _with_models,
)
from test_sim_model_closure import _run


@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("legacy", [False, True], ids=["full-closure", "sample-only"])
def test_worker_staged_files_of_the_selected_job(tmp_path, capsys, portable, legacy):
    """Both clients have the same files. Only the reused job saw a change."""
    left, a = _kept(tmp_path / "A")
    right, b = _kept(tmp_path / "B")
    limit = WORKER_CAPTURE_MODEL_INPUTS_REPORT_MAX
    files = [] if legacy else [(f"model-{i}.lib", LIB) for i in range(limit)]

    def job(job_id, digest):
        pairs = [*files, ("design.ngspice", digest)]
        sample = [{"name": name, "sha256": sha} for name, sha in pairs[:limit]]
        capture = {"model_inputs": sample}
        if not legacy:
            capture["model_inputs_closure"] = {
                "count": len(pairs),
                "sha256": model_inputs_closure_digest(pairs),
            }
        return {
            "job_id": job_id,
            "runner_model_inputs": sample,
            "worker_environment": capture,
        }

    for report, deck, digest in ((left, a, LIB), (right, b, CHANGED)):
        if portable:
            deck.write_text(_deck("$REQUEST_DIR/netlist.cir"))
        data = json.loads(report.read_text())
        data["corners"][0]["job_id"] = "old"
        env = data["environment"]
        env["staged_model_inputs"] = [
            {"name": name, "sha256": sha, "source_sha256": sha}
            for name, sha in [*files, ("design.ngspice", LIB)]
        ]
        old = {**job("old", digest), "record_status": "observed"}
        env["remote"] = {**job("fresh", LIB), "run": {"jobs": [old]}}
        report.write_text(json.dumps(data))
    assert _compare(left, right, "--format", "json") == 3
    result = json.loads(capsys.readouterr().out)
    assert result["deck"] == ("identical" if portable else "checkout_path_only")
    assert result["inputs_match"] is False
    for report in (left, right):
        _edit(report, lambda d: d["corners"][0].update(job_id="fresh"))
    assert _compare(left, right) == 0


@pytest.mark.parametrize(
    ("worker_name", "worker_digest"),
    [("x.lib", LIB), ("renamed.lib", LIB), ("y.lib", OTHER_LIB)],
    ids=["same-name", "renamed", "incomplete-table"],
)
def test_client_library_differs_from_both_worker_and_other_client(
    tmp_path, worker_name, worker_digest
):
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    for report, digest in ((left, OTHER_LIB), (right, CHANGED)):
        data = json.loads(report.read_text())
        data["corners"][0].update(
            job_id="job", process_sections=["tt"], process_section_lib_sha256=[LIB]
        )
        data["environment"].update(
            corner_section_libs=[{"name": "x.lib", "sha256": digest}],
            remote={
                "job_id": "job",
                "runner_corner_section_libs": [
                    {"name": worker_name, "sha256": worker_digest}
                ],
            },
        )
        if worker_name == "y.lib":
            # Only a different corner's library is known on the worker.
            data["environment"]["corner_section_libs"].append(
                {"name": "y.lib", "sha256": OTHER_LIB}
            )
        report.write_text(json.dumps(data))
    assert _compare(left, right) == 3


@pytest.mark.parametrize("change", ["nested", "client"])
def test_same_section_in_two_worker_libraries(tmp_path, change):
    """The job's own library indices distinguish the two 'tt' selections."""
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    for report, digest in ((left, LIB), (right, CHANGED)):
        data = json.loads(report.read_text())
        _with_models(data)
        env = data["environment"]
        job = env["remote"]
        other = job["runner_model_library_closure"][0][0]
        other.update(
            name="y.lib",
            section="tt",
            files={"secondary.lib": digest if change == "nested" else LIB},
        )
        # The client list can have a different order and different bytes.
        env["corner_section_libs"] = [
            {"name": "x.lib", "sha256": "3" * 64},
            {"name": "y.lib", "sha256": digest if change == "client" else OTHER_LIB},
        ]
        corner = data["corners"][0]
        data["corners"].append(
            {
                **corner,
                "process": "other",
                "corner_id": "other",
                "process_section_lib_sha256": [OTHER_LIB],
            }
        )
        report.write_text(json.dumps(data))
    assert _compare(left, right, corner=CORNER) == 0
    assert _compare(left, right, corner="other") == 3


def test_bundle_uses_the_ordered_default_and_override_digests(tmp_path):
    """Both groups use the same two libraries, but in opposite orders."""
    left, _ = _kept(tmp_path / "A")
    right, _ = _kept(tmp_path / "B")
    for report, digest in ((left, LIB), (right, CHANGED)):
        data = json.loads(report.read_text())
        data["corners"][0].update(
            job_id="job",
            process_sections=["tt", "ff"],
            process_section_lib_sha256=[LIB, OTHER_LIB],
        )
        default = {"library": "models.lib", "name": "x.lib", "files": {}}
        override = {"library": "corner_section_libs[0]", "name": "y.lib", "files": {}}
        data["environment"]["remote"] = {
            "job_id": "job",
            "runner_models_lib_sha256": LIB,
            "runner_corner_section_libs": [{"name": "y.lib", "sha256": OTHER_LIB}],
            "runner_model_library_closure": [
                [{**default, "section": "tt"}, {**override, "section": "ff"}],
                [
                    {**override, "section": "tt", "files": {"leaf": digest}},
                    {**default, "section": "ff"},
                ],
            ],
        }
        report.write_text(json.dumps(data))
    assert _compare(left, right) == 0
    for report in (left, right):
        _edit(
            report,
            lambda d: d["corners"][0].update(
                process_section_lib_sha256=[OTHER_LIB, LIB]
            ),
        )
    assert _compare(left, right) == 3


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_nested_model_changes_in_local_portable_decks(tmp_path, monkeypatch, capsys):
    _stub_subprocess_run(monkeypatch)
    reports = []
    for value in ("1k", "3k"):
        root = tmp_path / value
        (root / ".git").mkdir(parents=True)
        _write_body(root)
        (root / "x.lib").write_text(".lib tt\n.include devices.lib\n.endl tt\n")
        (root / "devices.lib").write_text(f"Rbottom out 0 {value}\n")
        data = _run(
            root,
            models={"lib": "x.lib"},
            process=["tt"],
            options={"keep_artifacts": True, "portable_artifacts": True},
        )
        report = root / "report.json"
        report.write_text(json.dumps(data))
        reports.append(report)
    assert _compare(*reports, "--format", "json", corner="tt/novdd/27C") == 3
    result = json.loads(capsys.readouterr().out)
    assert result["deck"] == "identical"
    assert result["inputs_match"] is False

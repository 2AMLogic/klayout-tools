"""Issue #12279: batch collection reports the build metadata each worker read
beside its digest evidence.

No ngspice and no AWS: the engine is stubbed, and the "worker" in the
end-to-end tests is `klt sim` itself run over the files the client uploaded.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from helpers.osdi_manifests import (
    SHA_A,
    SHA_B,
    available,
    build_document,
    directory_link_preload,
    sha256_of,
    stub_ngspice,
    unavailable,
    write_manifest,
    write_object,
    write_request,
)
from helpers.subprocess_fakes import (
    fake_completed,
    uploaded_input_bytes,
    uploaded_request_of,
)
from klayout_tools import sim, sim_osdi_manifest, sim_staging
from klayout_tools import sim_batch_features as sbf
from klayout_tools import sim_batch_job_identity as job_identity
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _status,
)

# --- batch: the worker is `klt sim` over the uploaded files ------------------


class _Fleet(_FakeRunner):
    """A fake fleet that keeps each job's uploaded inputs and, at collection,
    runs `klt sim` on them with that worker's own `$PDK_ROOT`."""

    def __init__(self, tmp_path: Path, worker_pdk_root) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.jobs_dir = tmp_path / "fleet"
        self.worker_pdk_root = worker_pdk_root  # job's first unit index -> root
        self.units: dict[str, int] = {}
        self.lock = threading.Lock()

    def __call__(self, argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            job_dir = self.jobs_dir / job_id
            job_dir.mkdir(parents=True)
            for name, payload in uploaded_input_bytes(argv).items():
                (job_dir / name).write_bytes(payload)
            points = document.get("_explicit_points") or [{}]
            self.units[job_id] = int(points[0].get("temperature_c", 0))
        return super().__call__(argv, timeout_s)

    def _outputs_for(self, s3_uri):
        job_id = s3_uri.partition("/jobs/")[2].split("/")[0]
        job_dir = self.jobs_dir / job_id
        with self.lock, pytest.MonkeyPatch.context() as worker:
            worker.setenv("PDK_ROOT", str(self.worker_pdk_root(self.units[job_id])))
            report = sim.run_sim(
                str(job_dir / "request.json"),
                backend="local",
                artifacts_dir=str(job_dir / "artifacts"),
            )
        return {"report.json": json.dumps(report)}


def _batch_overrides(tmp_path: Path) -> dict:
    return {
        "backend": "batch",
        "batch": {
            "bucket": FAKE_BUCKET,
            "region": "us-east-1",
            "provision_script_path": str(_provision_script(tmp_path)),
            "poll_interval_s": 0.0,
        },
    }


def _baked(root: Path, content: bytes, build_id: str | None) -> Path:
    """An image-baked object under a `$PDK_ROOT`."""
    obj = write_object(root / "osdi" / "baked.osdi", content)
    if build_id is not None:
        write_manifest(obj, build_document(build_id))
    return obj


_BAKED = "$PDK_ROOT/osdi/baked.osdi"


@pytest.mark.parametrize("worker_build", ["image-build", None])
def test_batch_reports_the_metadata_the_worker_read(
    tmp_path, monkeypatch, worker_build
):
    """Two staged objects share a basename, so one is renamed; a third is
    image-baked. The submitter's own same-named image model has metadata that
    must never stand in for the worker's."""
    stub_ngspice(monkeypatch)
    first = write_object(tmp_path / "a" / "model.osdi", b"first")
    second = write_object(tmp_path / "b" / "model.osdi", b"second")
    write_manifest(first, build_document("one"))
    write_manifest(second, build_document("two"))
    _baked(tmp_path / "client-pdk", b"image object", "client-build")
    image = _baked(tmp_path / "worker-pdk", b"image object", worker_build)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "client-pdk"))
    fleet = _Fleet(tmp_path, lambda _unit: tmp_path / "worker-pdk")
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    preload = ["a/model.osdi", _BAKED, "b/model.osdi"]
    path = write_request(
        tmp_path,
        preload,
        options={"stage_model_inputs": True, "osdi_preload": preload},
        **_batch_overrides(tmp_path),
    )

    report = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "artifacts"))

    environment = report["environment"]
    baked_build = (
        available(worker_build) if worker_build else unavailable("no_manifest")
    )
    assert environment["remote"]["runner_osdi_preload"] == [
        {"name": "model.osdi", "sha256": sha256_of(first), "build": available("one")},
        {"name": "baked.osdi", "sha256": sha256_of(image), "build": baked_build},
        {
            "name": "inc1_model.osdi",
            "sha256": sha256_of(second),
            "build": available("two"),
        },
    ]
    assert environment["osdi_preload_runner_resolved"] == [
        {
            "entry": _BAKED,
            "index": 1,
            "reason": "env_var",
            "sha256": sha256_of(image),
            "build": baked_build,
        }
    ]
    assert [e["build"] for e in environment["osdi_preload"]] == [
        available("one"),
        available("two"),
    ]
    assert [
        a["name"]
        for a in environment["staged_model_inputs"]
        if a["kind"] == "osdi_manifest"
    ] == ["model.osdi.build.json", "inc1_model.osdi.build.json"]


def test_sharded_batch_keeps_every_workers_metadata(tmp_path, monkeypatch):
    """Two workers report different builds for the same preload slot."""
    stub_ngspice(monkeypatch)
    cold = _baked(tmp_path / "pdk-cold", b"cold image", "cold-build")
    hot = _baked(tmp_path / "pdk-hot", b"hot image", "hot-build")
    fleet = _Fleet(
        tmp_path, lambda unit: tmp_path / ("pdk-cold" if unit < 0 else "pdk-hot")
    )
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    path = write_request(
        tmp_path,
        [_BAKED],
        corners={"temperature_c": [-40, 125]},
        **_batch_overrides(tmp_path),
    )

    report = sim.run_sim(str(path), hosts=2, artifacts_dir=str(tmp_path / "artifacts"))

    environment = report["environment"]
    assert [
        member["runner_osdi_preload"] for member in environment["remote"]["fleet"]
    ] == [
        [
            {
                "name": "baked.osdi",
                "sha256": sha256_of(obj),
                "build": available(build),
            }
        ]
        for obj, build in ((cold, "cold-build"), (hot, "hot-build"))
    ]
    (resolved,) = environment["osdi_preload_runner_resolved"]
    assert resolved["sha256"] is None
    assert resolved["build"] == unavailable("not_established")


# --- batch: collection from inner reports ------------------------------------


@pytest.mark.parametrize("hosts", [1, 2])
@pytest.mark.parametrize("published_first", [True, False])
def test_upload_matches_the_identity_when_a_sidecar_changes_between(
    tmp_path, monkeypatch, published_first, hosts
):
    """The sidecar appears, or goes, once the identity has been computed."""
    stub_ngspice(monkeypatch)
    obj = write_object(tmp_path / "model.osdi", b"one")
    sidecar = obj.with_name("model.osdi.build.json")
    if published_first:
        write_manifest(obj)
    noted: list[dict[str, str]] = []
    note = job_identity.note_input_identity

    def note_then_change(identity, staged=None):
        note(identity, staged)
        noted.append(dict(staged or {}))
        if published_first:
            sidecar.unlink()
        else:
            write_manifest(obj)

    monkeypatch.setattr(job_identity, "note_input_identity", note_then_change)
    fleet = _Fleet(tmp_path, lambda _unit: tmp_path)
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    path = write_request(
        tmp_path,
        ["model.osdi"],
        options={"stage_model_inputs": True, "osdi_preload": ["model.osdi"]},
        corners={"temperature_c": [25, 125]},
        remote={"hosts": hosts},
        **_batch_overrides(tmp_path),
    )

    sim.run_sim(str(path), artifacts_dir=str(tmp_path / "artifacts"))

    jobs = list(fleet.jobs_dir.iterdir())
    assert len(jobs) == hosts
    assert len(noted) == 1
    for job_dir in jobs:
        uploaded = {p.name: sha256_of(p) for p in job_dir.glob("model.osdi*")}
        assert uploaded == noted[0]
    assert ("model.osdi.build.json" in noted[0]) is published_first


@pytest.mark.parametrize("name", ["model.osdi", "./model.osdi"])
def test_batch_uses_first_capture_for_staging(tmp_path, monkeypatch, name):
    stub_ngspice(monkeypatch)
    obj = write_object(tmp_path / "model.osdi", b"one")
    sidecar = write_manifest(obj, build_document("first"))
    read = sim_osdi_manifest._read_manifest
    reads = []

    def publish_after_read(path):
        raw = read(path)
        if Path(path) == sidecar:
            reads.append(path)
            write_manifest(obj, build_document("second"))
        return raw

    monkeypatch.setattr(sim_osdi_manifest, "_read_manifest", publish_after_read)
    fleet = _Fleet(tmp_path, lambda _unit: tmp_path)
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    path = write_request(
        tmp_path,
        [name],
        options={"stage_model_inputs": True, "osdi_preload": [name]},
        **_batch_overrides(tmp_path),
    )

    environment = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "artifacts"))[
        "environment"
    ]

    assert len(reads) == 1
    assert environment["osdi_preload"][0]["build"] == available("first")
    assert environment["remote"]["runner_osdi_preload"][0]["build"] == available(
        "first"
    )


def test_batch_keeps_a_link_and_its_target_apart(tmp_path, monkeypatch):
    stub_ngspice(monkeypatch)
    obj = write_object(tmp_path / "installed" / "model.osdi", b"one")
    write_manifest(obj)
    link = tmp_path / "linked" / "model.osdi"
    link.parent.mkdir()
    link.symlink_to(obj)
    preload = ["installed/model.osdi", "linked/model.osdi"]
    fleet = _Fleet(tmp_path, lambda _unit: tmp_path)
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    path = write_request(
        tmp_path,
        preload,
        options={"stage_model_inputs": True, "osdi_preload": preload},
        **_batch_overrides(tmp_path),
    )

    report = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "artifacts"))

    environment = report["environment"]
    expected = [available(), unavailable("no_manifest")]
    assert [e["build"] for e in environment["osdi_preload"]] == expected
    remote = environment["remote"]["runner_osdi_preload"]
    assert [e["build"] for e in remote] == expected


def test_batch_at_the_file_limit_shares_a_copy_without_either_build(
    tmp_path, monkeypatch
):
    stub_ngspice(monkeypatch)
    obj = write_object(tmp_path / "installed" / "model.osdi", b"one")
    write_manifest(obj)
    link = tmp_path / "linked" / "model.osdi"
    link.parent.mkdir()
    link.symlink_to(obj)
    preload = ["installed/model.osdi", "linked/model.osdi"]
    monkeypatch.setattr(sim_staging, "MAX_STAGED_MODEL_FILES", 2)
    fleet = _Fleet(tmp_path, lambda _unit: tmp_path)
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    path = write_request(
        tmp_path,
        preload,
        options={"stage_model_inputs": True, "osdi_preload": preload},
        **_batch_overrides(tmp_path),
    )

    report = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "artifacts"))

    environment = report["environment"]
    assert [e["build"] for e in environment["osdi_preload"]] == [
        available(),
        unavailable("no_manifest"),
    ]
    assert [e["build"] for e in environment["remote"]["runner_osdi_preload"]] == [
        unavailable("staging_limit")
    ] * 2


def test_batch_reads_beside_the_object_behind_a_directory_link(tmp_path, monkeypatch):
    stub_ngspice(monkeypatch)
    name = directory_link_preload(tmp_path)
    obj = tmp_path / "installed" / "v1" / "model.osdi"
    # What folding `include/..` as text would name: other bytes, other build.
    decoy = write_object(tmp_path / "model.osdi", b"project copy")
    write_manifest(decoy, build_document("project-copy"))
    preload = [name]
    fleet = _Fleet(tmp_path, lambda _unit: tmp_path)
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    path = write_request(
        tmp_path,
        preload,
        options={"stage_model_inputs": True, "osdi_preload": preload},
        **_batch_overrides(tmp_path),
    )

    report = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "artifacts"))

    environment = report["environment"]
    assert environment["osdi_preload"][0]["build"] == available("installed-v1")
    assert environment["remote"]["runner_osdi_preload"] == [
        {
            "name": "model.osdi",
            "sha256": sha256_of(obj),
            "build": available("installed-v1"),
        }
    ]


def _inner(build: dict | None, sha256: str = SHA_A) -> dict:
    entry = {"name": "a.osdi", "sha256": sha256}
    if build is not None:
        entry["build"] = build
    return {"environment": {"osdi_preload": [entry]}}


def _joined(*reports: dict) -> dict:
    """The top-level runner-resolved entry after collecting `reports`."""
    resolved = {"entry": "$PDK_ROOT/a.osdi", "index": 0, "sha256": None}
    jobs = [sbf.collected_report_env({}, report) for report in reports]
    remote = jobs[0] if len(jobs) == 1 else {"fleet": jobs}
    sbf.attach_runner_osdi_digests(
        {"osdi_preload_runner_resolved": [resolved], "remote": remote}, "batch"
    )
    return resolved


def test_an_older_worker_report_keeps_its_digest_without_metadata():
    resolved = _joined(_inner(None))

    assert resolved["sha256"] == SHA_A
    assert resolved["build"] == unavailable("not_reported")


def test_shards_that_agree_share_one_block():
    resolved = _joined(_inner(available()), _inner(available()))

    assert resolved["build"] == available()


@pytest.mark.parametrize("other", [available("other"), None])
def test_shards_that_differ_only_in_metadata_keep_the_digest(other):
    resolved = _joined(_inner(available()), _inner(other))

    assert resolved["sha256"] == SHA_A
    assert resolved["build"] == unavailable("shards_disagree")


def test_shards_that_loaded_different_objects_attribute_no_metadata():
    resolved = _joined(_inner(available()), _inner(available(), SHA_B))

    assert resolved["sha256"] is None
    assert resolved["build"] == unavailable("not_established")

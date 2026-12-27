"""`klt sim` evidence records carry no cloud instance identity and no
submitter-side absolute path (issue #9187, operator ruling 2026-12-06).

Every payload a consumer might commit as public, append-only evidence is
walked recursively and must contain no key named `instance_id`,
`availability_zone` or `ami_id` and no EC2 instance / AMI id value: the
`batch` and `remote` run reports, the `--job-status` payload and the
`--dry-run` response. The run reports and the status payload must also carry
no string that is an absolute path under the submitting client's tmp, home or
repo root. The job id, the region and every provenance digest stay, and the
digests still verify against the bytes they were taken over.

Nothing here reaches AWS: the batch runs go through the shared fake-S3
transport (`helpers/fake_s3_batch.py`) and the `remote` run through a real
`RemoteLauncher` over the fake `aws` runner from `test_remote_launcher.py`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from helpers.fake_s3_batch import FakeS3BatchRunner
from helpers.subprocess_fakes import pointer_from_manifest
from klayout_tools import remote_launcher as rl
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli.sim_job_text import print_job_status_text
from klayout_tools.pex_sim_evidence import project_testbench_sides
from klayout_tools.sim_batch_worker_engine_build import portable_batch_report
from klayout_tools.sim_errors import SimError
from test_remote_launcher import _FakeAws, _write_manifest
from test_sim import (
    _base_remote_request,
    _install_fake_remote_transport,
    _staged_model_fixture,
    _write_body,
    _write_request,
)
from test_sim_batch import _batch_request, _config, _sim_report, _status

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The fleet harness really does publish these in `status.json` and the AMI
#: manifest, so every input below carries them: the emitters must be the
#: thing that drops them, not a fixture that never had them.
INSTANCE_ID = "i-0123456789abcdef0"
AMI_ID = "ami-0123456789abcdef0"
AVAILABILITY_ZONE = "us-east-1b"
DROPPED_KEYS = frozenset({"instance_id", "availability_zone", "ami_id"})
_ID_SHAPES = (
    re.compile(r"^i-[0-9a-f]{8,17}$"),
    re.compile(r"^ami-[0-9a-f]{8,17}$"),
)

_CLIENT_VERSION = "0.10.1.dev3+gabc1234"
_JOB_ID = "klt-sim-deadbeef"


def _leaves(value: object, path: str = ""):
    """Every mapping key and every string of a JSON-decoded ``value`` as
    ``(dotted path, text, is_key)``."""
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            yield child, key, True
            yield from _leaves(item, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}.{index}")
    elif isinstance(value, str):
        yield path, value, False


def offenders(payload: object, *client_roots: object) -> list[str]:
    """Every finding a public evidence record must not contain, as
    ``"<dotted.path>: <why>"`` (empty when the payload is clean). With no
    ``client_roots`` only the cloud-identity rules apply."""
    prefixes = tuple(f"{str(root).rstrip(os.sep)}{os.sep}" for root in client_roots)
    findings = []
    for path, text, is_key in _leaves(payload):
        if is_key and text in DROPPED_KEYS:
            findings.append(f"{path}: dropped key")
        elif not is_key and any(shape.match(text) for shape in _ID_SHAPES):
            findings.append(f"{path}: cloud id value {text!r}")
        elif not is_key and text.startswith(prefixes):
            findings.append(f"{path}: client absolute path")
    return findings


def _assert_clean(payload: object, *client_roots: object) -> None:
    assert offenders(payload, *client_roots) == []


def _client_roots(*extra: object) -> tuple[object, ...]:
    return (*extra, os.path.expanduser("~"), REPO_ROOT)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _status_document(state: str = "done") -> str:
    """One `status.json` as `batch-fleet-harness.sh`'s `write_status` emits
    it, real-shaped cloud identity included."""
    return _status(state, instance_id=INSTANCE_ID, ami_id=AMI_ID)


def _fake_ngspice(tmp_path: Path) -> Path:
    """A runnable stand-in for the client's `ngspice`, under the client's tmp
    root: a report that still recorded that path would carry one under it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ngspice = bin_dir / "ngspice"
    ngspice.write_text("#!/bin/sh\necho '** ngspice-99 : stub banner'\n")
    ngspice.chmod(0o755)
    return ngspice


def _batch_repo(tmp_path: Path) -> tuple[Path, Path, dict]:
    """A submitting client's repo under ``tmp_path`` (`.git` marks the repo
    root) holding the netlist and the batch request."""
    (tmp_path / ".git").mkdir()
    netlist = _write_body(tmp_path)
    request = _batch_request(
        tmp_path, options={"ngspice_binary": str(_fake_ngspice(tmp_path))}
    )
    return netlist, _write_request(tmp_path, request), request


def _fake_s3_batch(tmp_path: Path, monkeypatch, status: str) -> FakeS3BatchRunner:
    """Route `sim_batch`'s default command runner and poll sleep at the shared
    fake-S3 transport: every `status.json` read answers ``status``."""
    keep = tmp_path / "kept"
    keep.mkdir()
    runner = FakeS3BatchRunner(keep)
    runner.statuses = [status]
    runner.outputs = {"report.json": _sim_report()}
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    monkeypatch.setattr(sb.time, "sleep", lambda seconds: None)
    return runner


def _publish_manifest(tmp_path: Path, monkeypatch, klt_version: str) -> None:
    """Point the pre-launch runner check at a manifest whose image carries a
    real-shaped AMI id, with the client version pinned next to it."""
    manifest = _write_manifest(
        tmp_path,
        [
            {
                "pdk": "sky130A",
                "region": "us-east-1",
                "ami_id": AMI_ID,
                "pdk_snapshot": "sky130A-2026.06.01",
                "ngspice_version": "46",
                "klt_version": klt_version,
                "klt_ref": "3a75c3ae705b",
                "built_at": "2026-06-01T00:00:00Z",
            }
        ],
    )
    monkeypatch.setenv(rl.AMI_MANIFEST_ENV_VAR, str(manifest))
    monkeypatch.setattr(
        sb.sim_batch_image,
        "read_batch_runner_pointer",
        pointer_from_manifest(manifest),
    )
    monkeypatch.setattr(sb._provenance, "klt_version", lambda: _CLIENT_VERSION)


# --------------------------------------------------------------------------- #
# batch: the run report
# --------------------------------------------------------------------------- #


def test_batch_report_carries_no_cloud_identity_or_client_path(tmp_path, monkeypatch):
    netlist, request_path, _ = _batch_repo(tmp_path)
    _fake_s3_batch(tmp_path, monkeypatch, _status_document())

    report = sim.run_sim(str(request_path))

    _assert_clean(report, *_client_roots(tmp_path))
    environment = report["environment"]
    assert "client_ngspice_binary" not in environment
    assert environment["engine_host"] == "worker"
    assert environment["client_engine_build"]["probe"] == "ok"
    assert report["netlist"] == {"path": "body.spice", "scope": "repo"}
    digest = _sha256(netlist)
    assert environment["netlist_sha256"] == digest
    assert [entry["sha256"] for entry in environment["netlist_closure"]] == [digest]
    assert report["provenance"]["input"]["content_hash"] == f"sha256:{digest}"


def test_batch_report_keeps_job_identity_and_instance_kind(tmp_path, monkeypatch):
    _, request_path, _ = _batch_repo(tmp_path)
    _fake_s3_batch(tmp_path, monkeypatch, _status_document())

    remote = sim.run_sim(str(request_path))["environment"]["remote"]

    assert remote["provider"] == "aws-batch-fleet"
    assert remote["job_id"].startswith("klt-sim-")
    assert remote["region"] == "us-east-1"
    assert remote["instance_type"] == "c7i.4xlarge"
    assert remote["lifecycle"] == "spot"
    assert remote["spot"] is True


def test_batch_environment_projects_the_job_not_the_cloud_identity(tmp_path):
    """The one projection every batch verb's ``environment.remote`` and each
    ``fleet[]`` member is built through."""
    block = sb.batch_environment(
        _config(tmp_path), _JOB_ID, json.loads(_status_document())
    )

    assert DROPPED_KEYS.isdisjoint(block)
    assert {INSTANCE_ID, AMI_ID, AVAILABILITY_ZONE}.isdisjoint(block.values())
    assert block["job_id"] == _JOB_ID
    assert block["region"] == "us-east-1"
    assert block["instance_type"] == "c7i.4xlarge"
    assert block["lifecycle"] == "spot"


def test_sharded_batch_report_fleet_members_are_clean(tmp_path, monkeypatch):
    _, request_path, request = _batch_repo(tmp_path)
    request["corners"] = {"temperature_c": [-40, 27]}
    request_path.write_text(json.dumps(request))
    _fake_s3_batch(tmp_path, monkeypatch, _status_document())

    remote = sim.run_sim(str(request_path), hosts=2)["environment"]["remote"]

    assert len(remote["fleet"]) == 2
    for member in remote["fleet"]:
        assert member["job_id"].startswith("klt-sim-")
        assert member["region"] == "us-east-1"
        assert member["instance_type"] == "c7i.4xlarge"
    _assert_clean(remote, *_client_roots(tmp_path))


def test_batch_report_is_clean_under_portable_paths_too(tmp_path, monkeypatch):
    """`--portable-paths` finds nothing left to omit, flagged or not."""
    _, request_path, _ = _batch_repo(tmp_path)
    _fake_s3_batch(tmp_path, monkeypatch, _status_document())

    report = sim.run_sim(str(request_path))
    flagged = portable_batch_report(report, enabled=True, backend="batch")

    assert flagged == report
    _assert_clean(flagged, *_client_roots(tmp_path))


# --------------------------------------------------------------------------- #
# batch: --job-status
# --------------------------------------------------------------------------- #


def test_job_status_payload_carries_no_cloud_identity(tmp_path, monkeypatch):
    _, _, request = _batch_repo(tmp_path)
    _fake_s3_batch(tmp_path, monkeypatch, _status_document("running"))

    status = sba.read_job_status(request, _JOB_ID)

    _assert_clean(status, *_client_roots(tmp_path))
    assert status["job_id"] == _JOB_ID
    assert status["region"] == "us-east-1"
    assert status["instance"] == {
        "instance_type": "c7i.4xlarge",
        "region": "us-east-1",
        "lifecycle": "spot",
        "spot": True,
        "concurrency": "2",
        "physical_cores": "8",
        "vcpus": "16",
    }


def test_job_status_text_reports_the_region_not_the_zone(tmp_path, monkeypatch, capsys):
    _, _, request = _batch_repo(tmp_path)
    _fake_s3_batch(tmp_path, monkeypatch, _status_document("running"))

    print_job_status_text(sba.read_job_status(request, _JOB_ID))

    out = capsys.readouterr().out
    assert "instance: c7i.4xlarge (spot, us-east-1)" in out
    assert AVAILABILITY_ZONE not in out
    assert INSTANCE_ID not in out and AMI_ID not in out


def test_job_status_instance_block_survives_a_bare_status(tmp_path, monkeypatch):
    """No ``instance`` block at all when `status.json` carries none of its fields."""
    _, _, request = _batch_repo(tmp_path)
    bare = json.dumps({"job_id": _JOB_ID, "state": "done"})
    _fake_s3_batch(tmp_path, monkeypatch, bare)

    status = sba.read_job_status(request, _JOB_ID)

    assert "instance" not in status
    assert status["state"] == "done"


# --------------------------------------------------------------------------- #
# batch: --dry-run and the pre-launch runner diagnostics
# --------------------------------------------------------------------------- #


def test_dry_run_response_publishes_runner_identities_without_the_ami(
    tmp_path, monkeypatch
):
    _, request_path, _ = _batch_repo(tmp_path)
    _publish_manifest(tmp_path, monkeypatch, "0.10.1")

    dry_run = sim.run_sim(str(request_path), dry_run=True)

    # Not the client-path rule: a dry run echoes the request's own
    # ``netlist`` path verbatim, a documented shape that predates #9187.
    assert offenders(dry_run) == []
    assert dry_run["published_runner"] == {
        "status": "match",
        "client_klt_version": _CLIENT_VERSION,
        "images": [
            {
                "pdk": "sky130A",
                "region": "us-east-1",
                "klt_version": "0.10.1",
                "klt_ref": "3a75c3ae705b",
                "pdk_variants": None,
                "open_pdks_commit": None,
                "ngspice_version": "46",
                "pdk_snapshot": "sky130A-2026.06.01",
            }
        ],
    }


def test_runner_version_mismatch_names_pdk_region_and_version_never_the_ami(
    tmp_path, monkeypatch, capsys
):
    _, request_path, _ = _batch_repo(tmp_path)
    _publish_manifest(tmp_path, monkeypatch, "0.9.0")

    with pytest.raises(SimError) as raised:
        sim.run_sim(str(request_path))

    message = str(raised.value)
    assert raised.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    assert "klt 0.9.0" in message and "from ref 3a75c3ae705b" in message
    assert "pdk sky130A, region us-east-1" in message
    assert "ami-" not in message
    assert "ami-" not in capsys.readouterr().err


def test_runner_version_warning_names_pdk_region_and_version_never_the_ami(
    tmp_path, monkeypatch, capsys
):
    _, _, request = _batch_repo(tmp_path)
    request["batch"]["runner_version_check"] = "warn"
    _publish_manifest(tmp_path, monkeypatch, "0.9.0")
    _fake_s3_batch(tmp_path, monkeypatch, _status_document())

    sim.run_sim(str(_write_request(tmp_path, request)))

    err = capsys.readouterr().err
    assert "klt 0.9.0" in err and "submitting anyway" in err
    assert "ami-" not in err


# --------------------------------------------------------------------------- #
# remote: the run report
# --------------------------------------------------------------------------- #


def _install_remote_backend(monkeypatch, tmp_path: Path) -> None:
    """The `remote` backend with the real ``RemoteLauncher`` (so its own
    ``provision()`` builds the reported block) over a canned ``aws`` runner."""
    manifest = _write_manifest(
        tmp_path,
        [
            {
                "pdk": "sky130A",
                "region": "us-east-1",
                "ami_id": AMI_ID,
                "pdk_snapshot": "sky130A-2026.06.01",
                "ngspice_version": "46",
                "built_at": "2026-06-01T00:00:00Z",
            }
        ],
    )

    def launcher(**kwargs) -> rl.RemoteLauncher:
        aws = _FakeAws(manifest)
        aws.respond("ec2", "create-security-group", "sg-new")
        aws.respond("ec2", "run-instances", INSTANCE_ID)
        aws.respond("ec2", "describe-instances", "203.0.113.9")
        kwargs.update(
            manifest_path=manifest,
            aws_runner=aws,
            sleep_fn=lambda seconds: None,
        )
        return rl.RemoteLauncher(**kwargs)

    _install_fake_remote_transport(monkeypatch)
    monkeypatch.setattr(sim, "RemoteLauncher", launcher)


def test_remote_report_carries_no_cloud_identity_or_client_path(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    _write_body(tmp_path)
    request = _base_remote_request(
        remote={
            "region": "us-east-1",
            "key_name": "fake-key",
            "ssh_key_path": str(tmp_path / "fake.pem"),
            "launcher_cidr": "203.0.113.4/32",
        }
    )
    _install_remote_backend(monkeypatch, tmp_path)

    report = sim.run_sim(str(_write_request(tmp_path, request)))

    _assert_clean(report, *_client_roots(tmp_path))
    environment = report["environment"]
    assert "client_ngspice_binary" not in environment
    remote = environment["remote"]
    assert remote["provider"] == "aws"
    assert remote["region"] == "us-east-1"
    assert remote["instance_type"] == "c7i.4xlarge"
    assert remote["pdk_snapshot"] == "sky130A-2026.06.01"
    assert isinstance(remote["spin_up_s"], float)


def test_remote_report_keeps_model_digests_that_verify(tmp_path, monkeypatch):
    """A staged-model remote run: every client path field is repo-relative
    and every netlist, section and OSDI digest still matches the bytes it
    was taken over."""
    src = tmp_path / "src"
    src.mkdir()
    (tmp_path / ".git").mkdir()
    request_path = _write_request(src, _staged_model_fixture(src))
    _install_remote_backend(monkeypatch, tmp_path)

    report = sim.run_sim(str(request_path))

    _assert_clean(report, *_client_roots(tmp_path))
    environment = report["environment"]
    assert environment["netlist_sha256"] == _sha256(src / "body.spice")
    assert environment["models_lib"] == {
        "path": "src/pdk/sky130A/libs.tech/ngspice/sky130.lib.spice",
        "scope": "repo",
    }
    assert environment["corner_section_libs"] == [
        {
            "name": "res.lib",
            "path": "src/pdk/sky130A/fam/res.lib",
            "scope": "repo",
            "sha256": _sha256(src / "pdk" / "sky130A" / "fam" / "res.lib"),
        }
    ]
    assert [
        (entry["name"], entry["path"], entry["scope"], entry["sha256"])
        for entry in environment["osdi_preload"]
    ] == [
        (
            "psp103.osdi",
            "src/osdi/psp103.osdi",
            "repo",
            _sha256(src / "osdi" / "psp103.osdi"),
        ),
        (
            "r3_cmc.osdi",
            "src/osdi/r3_cmc.osdi",
            "repo",
            _sha256(src / "osdi" / "r3_cmc.osdi"),
        ),
    ]


# --------------------------------------------------------------------------- #
# downstream projections
# --------------------------------------------------------------------------- #


def test_pex_side_evidence_needs_no_client_binary_key():
    """`klt pex` copies `client_ngspice_binary` only when present, so a sim
    report without it projects unchanged (no key, no null)."""
    sim_report = {"environment": {"engine": "ngspice", "engine_host": "worker"}}

    sides = project_testbench_sides(sim_report, None)["sides"]

    assert sides["schematic"]["environment"] == {
        "engine": "ngspice",
        "engine_host": "worker",
    }
    assert sides["extracted"] is None

"""Issue #12279: which sidecar belongs to a preload entry, and what staging
does when a second copy of an object would not fit its limits. No ngspice and
no AWS.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.osdi_manifests import (
    available,
    build_document,
    directory_link_preload,
    sha256_of,
    stage_osdi,
    stub_ngspice,
    write_manifest,
    write_object,
    write_request,
)
from klayout_tools import sim
from klayout_tools import sim_osdi_manifest as om
from klayout_tools import sim_staging as st


@pytest.mark.parametrize("project_copy", [False, True])
def test_sidecar_is_read_beside_the_object_the_preload_opens(
    tmp_path, monkeypatch, project_copy
):
    stub_ngspice(monkeypatch)
    name = directory_link_preload(tmp_path)
    if project_copy:
        decoy = write_object(tmp_path / "model.osdi", b"installed")
        write_manifest(decoy, build_document("project-copy"))
    netlist = tmp_path / "body.spice"

    report = sim.run_sim(
        str(write_request(tmp_path, [name])), artifacts_dir=str(tmp_path / "out")
    )
    job = stage_osdi(tmp_path, netlist, [name])

    (entry,) = report["environment"]["osdi_preload"]
    assert entry["build"] == available("installed-v1")
    installed = tmp_path.resolve() / "installed" / "v1" / "model.osdi"
    binary, manifest = job.model_assets
    assert binary.source_path == str(installed)
    assert manifest.source_path == f"{installed}.build.json"
    assert manifest.source_sha256 == sha256_of(Path(manifest.source_path))


@pytest.mark.parametrize("spare", [True, False])
@pytest.mark.parametrize("limit", ["MAX_STAGED_MODEL_FILES", "MAX_STAGED_MODEL_BYTES"])
@pytest.mark.parametrize("target_has_sidecar", [True, False])
def test_optional_copy_never_exceeds_a_staging_limit(
    tmp_path, monkeypatch, target_has_sidecar, limit, spare
):
    """One object twice, only one spelling of it with a sidecar. A second
    copy is made while it fits; otherwise the two share one, without either's
    metadata, and the request stays valid."""
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "installed" / "model.osdi", b"x" * 4096)
    link = tmp_path / "linked" / "model.osdi"
    link.parent.mkdir()
    link.symlink_to(obj)
    write_manifest(obj if target_has_sidecar else link)
    names = ["installed/model.osdi", "linked/model.osdi"]
    # Files: object, copy, one sidecar. Bytes: one object and its record fit,
    # a second object does not.
    values = {"MAX_STAGED_MODEL_FILES": (3, 2), "MAX_STAGED_MODEL_BYTES": (10000, 6000)}
    monkeypatch.setattr(st, limit, values[limit][0 if spare else 1])

    job = stage_osdi(tmp_path, netlist, names)

    staged = job.request["options"]["osdi_preload"]
    sidecars = {
        f.staged_name: json.loads(f.content)
        for f in job.model_files
        if f.staged_name.endswith(".build.json")
    }
    if spare:
        assert staged == ["model.osdi", "inc1_model.osdi"]
        with_sidecar = staged[0 if target_has_sidecar else 1]
        assert list(sidecars) == [with_sidecar + ".build.json"]
        assert "klt_unavailable" not in sidecars[with_sidecar + ".build.json"]
        return
    assert staged == ["model.osdi", "model.osdi"]
    assert len(job.model_files) == 1 + len(sidecars)
    if target_has_sidecar:
        assert sidecars == {
            "model.osdi.build.json": {
                "klt_unavailable": "staging_limit",
                "object_sha256": sha256_of(obj),
                "schema_version": 1,
            }
        }
    else:
        assert sidecars == {}


def test_an_object_without_a_sidecar_is_not_hashed_to_look_for_one(
    tmp_path, monkeypatch
):
    obj = write_object(tmp_path / "a.osdi", b"one")
    monkeypatch.setattr(om, "sha256_file", lambda path: pytest.fail(path))

    assert om.staged_manifest(str(obj)) is None

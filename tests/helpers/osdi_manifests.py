"""Build-manifest fixtures (issue #12279), shared by the
``test_sim_osdi_manifest*.py`` modules."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_staging

SHA_A = "a" * 64
SHA_B = "b" * 64


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_document(build_id: str = "build-1", flags: list[str] | None = None) -> dict:
    return {
        "schema_version": 1,
        "source": {
            "revision": "dwarning/VA-Models@6099b4e",
            "inputs": [{"name": "vacode111/bsimcmg.va", "sha256": SHA_A}],
        },
        "compiler": {
            "name": "openvaf-r",
            "version": "osdi_0.4-153-g2e066436",
            "build_id": build_id,
        },
        "target": "x86_64-unknown-linux-gnu",
        "flags": [] if flags is None else flags,
        "pdk_bundle": "store:1.2.3",
    }


def available(build_id: str = "build-1", flags: list[str] | None = None) -> dict:
    block = build_document(build_id, flags)
    del block["schema_version"]
    return {"status": "available", **block}


def write_manifest(obj: Path, document: dict | None = None) -> Path:
    """Write `obj`'s sidecar, bound to its current bytes."""
    path = obj.with_name(obj.name + ".build.json")
    body = {"object_sha256": sha256_of(obj), **(document or build_document())}
    path.write_text(json.dumps(body))
    return path


def write_object(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def unavailable(reason: str) -> dict:
    return {"status": "unavailable", "reason": reason}


def stub_ngspice(monkeypatch) -> None:
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if "ngspice" not in os.path.basename(str(cmd[0])):
            return real_run(cmd, *args, **kwargs)
        if "-o" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_text("vout = 1.00000e+00\n")
        return fake_completed("** ngspice-46\n")

    monkeypatch.setattr(subprocess, "run", fake_run)


def stage_osdi(tmp_path: Path, netlist: Path, osdi_preload: list[str], **kwargs):
    request = {"options": {"stage_model_inputs": True, "osdi_preload": osdi_preload}}
    return sim_staging.stage_sim_job(
        request,
        str(netlist),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend="batch",
        **kwargs,
    )


def directory_link_preload(tmp_path: Path) -> str:
    """``include/../model.osdi`` opens ``installed/v1/model.osdi``; folding the
    ``..`` as text names ``model.osdi`` in the request directory instead."""
    obj = write_object(tmp_path / "installed" / "v1" / "model.osdi", b"installed")
    write_manifest(obj, build_document("installed-v1"))
    (obj.parent / "include").mkdir()
    (tmp_path / "include").symlink_to(obj.parent / "include")
    return "include/../model.osdi"


def write_request(tmp_path: Path, osdi_preload: list[str], **overrides) -> Path:
    (tmp_path / "body.spice").write_text("R1 out 0 1k\n")
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [
            {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=1u"}
        ],
        "options": {"osdi_preload": osdi_preload},
    }
    request.update(overrides)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path

"""Absolute in-tree inputs reach the batch worker as archive members (issue
#8318, `src/klayout_tools/place_and_route_batch_job.py`).

The worker extracts the request tree into a fresh directory and runs the
unit request there, so an absolute ``netlist``, ``macros[].lef``/``gds`` or
``floorplan.def_path`` naming the submit host's filesystem fails after
relocation (OpenROAD ``ORD-0003`` for the DEF). Each such value must be
staged as its archive-relative name, on both submit paths (one job, and one
job per rebuild corner), without touching the caller's request file or dict,
and an input outside the tree must still be refused before any upload.

Reuses `test_place_and_route_batch`'s fake transport: nothing leaves this
host and OpenROAD never runs. The generated worker command itself is run
with ``bash`` against a stub ``klt`` that resolves each declared input the
way the local backend does (relative to the request directory, absolute
verbatim) after the submitted inputs have been moved away.
"""

# ruff: noqa: F401, F811  (the `fake` fixture is imported from the sibling test module)

from __future__ import annotations

import copy
import json
import os
import sys
import tarfile
from pathlib import Path
from subprocess import run as _real_run  # bound before the fixture's OpenROAD spy

import pytest

import test_place_and_route_batch as batch_tests
from klayout_tools import _provenance
from klayout_tools import place_and_route_batch as par_batch
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import _write_macro_lef
from test_place_and_route_batch import _FakeRunner, fake
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: A runner version past the place-and-route capability floor, so the
#: generated command's preflight lets the stub ``klt`` run.
RUNNER_VERSION = "0.7.1"

#: Archive member each absolute input must become.
MEMBERS = {
    "netlist": "gcd_synth.v",
    "def_path": "floorplans/top.def",
    "lef": "macros/blk.lef",
    "gds": "macros/blk.gds",
}

_STUB_KLT = """#!{python}
import json, os, sys
if sys.argv[1:2] == ["--version"]:
    print("klt {version}")
    sys.exit(0)
request = json.load(open(sys.argv[2], encoding="utf-8"))
named = {{"netlist": request["netlist"], "def_path": request["floorplan"]["def_path"]}}
for macro in request.get("macros") or []:
    named["lef"], named["gds"] = macro["lef"], macro["gds"]
missing = {{k: v for k, v in named.items() if not os.path.isfile(v)}}
if missing:
    sys.stderr.write("input not found: %s\\n" % json.dumps(missing))
    sys.exit(1)
os.makedirs(".klt/place-and-route", exist_ok=True)
open(".klt/place-and-route/top_floorplan.odb", "w").write("odb")
print(json.dumps({{"status": "ok", "cwd": os.getcwd(), "inputs": named}}))
"""


def _absolute_inputs(fake: _FakeRunner, pdk: dict | None = None) -> dict:
    """Rewrite the fixture request so all four declared inputs are absolute
    paths inside the request tree; return the request as written."""
    root = Path(fake.request_path).parent
    (root / "floorplans").mkdir()
    (root / "floorplans" / "top.def").write_text("VERSION 5.8 ;\n", encoding="utf-8")
    (root / "macros").mkdir()
    _write_macro_lef(root / "macros" / "blk.lef", "blk")
    (root / "macros" / "blk.gds").write_bytes(b"\x00\x06\x00\x02\x02\x58")
    request = json.loads(Path(fake.request_path).read_text(encoding="utf-8"))
    request["netlist"] = str(root / MEMBERS["netlist"])
    request["floorplan"] = {
        "method": "def",
        "def_path": str(root / MEMBERS["def_path"]),
    }
    request["macros"] = [
        {
            "instance": "u_blk",
            "lef": str(root / MEMBERS["lef"]),
            "gds": str(root / MEMBERS["gds"]),
            "x_um": 1,
            "y_um": 1,
        }
    ]
    if pdk is not None:
        request["pdk"] = {"cell_library": "sky130_fd_sc_hd", **pdk}
    request["batch"] = {"poll_interval_s": 0}
    Path(fake.request_path).write_text(json.dumps(request), encoding="utf-8")
    return request


def _staged(unit: dict) -> dict:
    return {
        "netlist": unit["netlist"],
        "def_path": unit["floorplan"]["def_path"],
        "lef": unit["macros"][0]["lef"],
        "gds": unit["macros"][0]["gds"],
    }


def _run_worker(fake: _FakeRunner, job_id: str, tmp_path: Path):
    """Run job ``job_id``'s uploaded ``cmd`` offline: its ``inputs/`` are
    the fake bucket's copies, ``klt`` is the path-resolving stub."""
    job = json.loads(fake.upload(job_id, "job.json").read_text(encoding="utf-8"))
    bin_dir = tmp_path.parent / f"{tmp_path.name}-bin"
    bin_dir.mkdir(exist_ok=True)
    klt = bin_dir / "klt"
    klt.write_text(
        _STUB_KLT.format(python=sys.executable, version=RUNNER_VERSION),
        encoding="utf-8",
    )
    klt.chmod(0o755)
    out = tmp_path.parent / f"{tmp_path.name}-out-{job_id}"
    out.mkdir()
    result = _real_run(
        ["bash", "-c", job["cmd"]],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "EDA_INPUT_DIR": str(fake.upload(job_id, "")),
            "EDA_OUTPUT_DIR": str(out),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return result, out


def _move_inputs_away(root: Path) -> None:
    """The submit host's copies are gone: the worker has only the archive."""
    away = root.parent / f"{root.name}-moved-away"
    away.mkdir()
    for member in MEMBERS.values():
        os.replace(root / member, away / member.replace("/", "_"))


def _submit(fake, monkeypatch, request: dict) -> tuple[bytes, dict]:
    monkeypatch.setattr(_provenance, "klt_version", lambda: RUNNER_VERSION)
    monkeypatch.setattr(batch_tests, "CLIENT_VERSION", RUNNER_VERSION)
    on_disk = Path(fake.request_path).read_bytes()
    snapshot = copy.deepcopy(request)
    return on_disk, snapshot


@pytest.mark.parametrize(
    ("pdk", "jobs"),
    [
        pytest.param({"corner": CORNERS[0]}, 1, id="single"),
        pytest.param({"rebuild_corners": [CORNERS[1]]}, 1, id="single-rebuild"),
        pytest.param(None, len(CORNERS), id="corners"),
    ],
)
def test_absolute_in_tree_inputs_run_after_relocation_issue_8318(
    fake, tmp_path, monkeypatch, pdk, jobs
):
    request = _absolute_inputs(fake, pdk)
    on_disk, snapshot = _submit(fake, monkeypatch, request)

    report = run_place_and_route(fake.request_path, backend="batch")

    assert report["status"] == "ok"
    assert len(fake.launched) == jobs
    # The caller's request is untouched, on disk and in memory.
    assert Path(fake.request_path).read_bytes() == on_disk
    assert request == snapshot
    _move_inputs_away(tmp_path)
    for job_id in fake.launched:
        unit = json.loads(fake.upload(job_id, "request.json").read_text())
        assert _staged(unit) == MEMBERS
        with tarfile.open(fake.upload(job_id, "tree.tar.gz")) as archive:
            assert set(MEMBERS.values()) <= set(archive.getnames())

        result, out = _run_worker(fake, job_id, tmp_path)

        assert result.returncode == 0, result.stderr
        worker = json.loads((out / "report.json").read_text(encoding="utf-8"))
        assert worker["inputs"] == MEMBERS
        assert not worker["cwd"].startswith(str(tmp_path))
        assert (out / "artifacts" / "top_floorplan.odb").is_file()


@pytest.mark.parametrize("field", sorted(MEMBERS))
@pytest.mark.parametrize(
    "pdk", [{"corner": CORNERS[0]}, None], ids=["single", "corners"]
)
def test_outside_tree_input_is_refused_before_upload_issue_8318(
    fake, tmp_path, monkeypatch, field, pdk
):
    request = _absolute_inputs(fake, pdk)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    source = tmp_path / MEMBERS[field]
    moved = outside / source.name
    os.replace(source, moved)
    if field == "netlist":
        request["netlist"] = str(moved)
    elif field == "def_path":
        request["floorplan"]["def_path"] = str(moved)
    else:
        request["macros"][0][field] = str(moved)
    Path(fake.request_path).write_text(json.dumps(request), encoding="utf-8")
    _submit(fake, monkeypatch, request)

    with pytest.raises(PlaceAndRouteError) as exc:
        run_place_and_route(fake.request_path, backend="batch")

    assert exc.value.code == par_batch.BATCH_INPUT_OUTSIDE_TREE_CODE
    assert fake.launched == []
    assert not any(path.is_file() for path in fake.keep_dir.rglob("*"))


def _tree(tmp_path: Path) -> tuple[Path, dict]:
    root = tmp_path / "real"
    (root / "fp").mkdir(parents=True)
    (root / "top.v").write_text("module top; endmodule\n", encoding="utf-8")
    (root / "fp" / "top.def").write_text("VERSION 5.8 ;\n", encoding="utf-8")
    request = {
        "netlist": str(root / "top.v"),
        "pdk": {"cell_library": "x", "rebuild_corners": ["a", "b"]},
        "floorplan": {"method": "def", "def_path": str(root / "fp" / "top.def")},
        "backend": "batch",
    }
    return root, request


def test_symlinked_request_dir_stages_real_path_inputs_by_member_issue_8318(tmp_path):
    root, request = _tree(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    snapshot = copy.deepcopy(request)

    members = {name for _, name in par_batch.package_tree(request, str(link))}
    unit = par_batch.unit_request(request, "b", str(link))

    assert unit["netlist"] == "top.v"
    assert unit["floorplan"]["def_path"] == "fp/top.def"
    assert {unit["netlist"], unit["floorplan"]["def_path"]} <= members
    assert unit["pdk"] == {"cell_library": "x", "corner": "b"}
    assert request == snapshot


def test_in_tree_symlinked_def_stages_its_archived_target_issue_8318(tmp_path):
    root, request = _tree(tmp_path)
    (root / "fp" / "alias.def").symlink_to(root / "fp" / "top.def")
    request["floorplan"]["def_path"] = str(root / "fp" / "alias.def")

    members = {name for _, name in par_batch.package_tree(request, str(root))}
    unit = par_batch.unit_request(request, "a", str(root))

    assert unit["floorplan"]["def_path"] in members
    assert (root / unit["floorplan"]["def_path"]).read_text() == "VERSION 5.8 ;\n"


def test_relative_inputs_are_staged_unchanged_issue_8318(tmp_path):
    root, request = _tree(tmp_path)
    request["netlist"] = "top.v"
    request["floorplan"]["def_path"] = "fp/../fp/top.def"

    unit = par_batch.unit_request(request, "a", str(root))

    assert unit["netlist"] == "top.v"
    assert unit["floorplan"]["def_path"] == "fp/../fp/top.def"

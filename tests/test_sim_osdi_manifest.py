"""Issue #12279: a report says how each loaded OSDI object was built.

An object's SHA-256 does not say which Verilog-A sources or compiler settings
produced it. A sidecar manifest, `<object>.build.json`, does, and every report
entry that names an object carries a `build` block read from it -- or an
explicit reason why the metadata is unavailable.

This module covers the manifest, local reports and staging; batch collection
is in `test_sim_osdi_manifest_batch.py`. No ngspice and no AWS.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.osdi_manifests import (
    SHA_A,
    SHA_B,
    available,
    build_document,
    sha256_of,
    stub_ngspice,
    unavailable,
    write_manifest,
    write_object,
    write_request,
)
from klayout_tools import sim
from klayout_tools import sim_osdi_manifest as om
from klayout_tools import sim_staging as st

# --- the manifest ------------------------------------------------------------


def test_capture_reports_the_documented_fields_and_nothing_else(tmp_path):
    obj = write_object(tmp_path / "a.osdi", b"one")
    write_manifest(obj, {**build_document(), "builder_home": "/home/someone"})

    assert om.capture_build(str(obj), sha256_of(obj)) == available()


def test_capture_reports_unknown_values_as_null(tmp_path):
    obj = write_object(tmp_path / "a.osdi", b"one")
    write_manifest(obj, {"schema_version": 1})

    assert om.capture_build(str(obj), sha256_of(obj)) == {
        "status": "available",
        "source": {"revision": None, "inputs": None},
        "compiler": {"name": None, "version": None, "build_id": None},
        "target": None,
        "flags": None,
        "pdk_bundle": None,
    }


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[1]",
        "[" * 100_000,
        " " * (64 * 1024 + 1),
    ],
)
def test_capture_refuses_a_file_that_is_not_a_manifest(tmp_path, text):
    obj = write_object(tmp_path / "a.osdi", b"one")
    (tmp_path / "a.osdi.build.json").write_text(text)

    assert om.capture_build(str(obj), sha256_of(obj)) == unavailable("malformed")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"schema_version": 2}, "unsupported_schema"),
        ({"schema_version": "1"}, "unsupported_schema"),
        ({"schema_version": True}, "unsupported_schema"),
        ({"object_sha256": None}, "malformed"),
        ({"object_sha256": "abc"}, "malformed"),
        ({"object_sha256": SHA_B}, "digest_mismatch"),
        ({"source": "main"}, "malformed"),
        ({"source": {"inputs": {}}}, "malformed"),
        ({"source": {"inputs": [{"sha256": SHA_A}]}}, "malformed"),
        ({"source": {"inputs": [{"name": "a.va", "sha256": "x"}]}}, "malformed"),
        ({"source": {"inputs": ["a.va"]}}, "malformed"),
        ({"compiler": ["openvaf-r"]}, "malformed"),
        ({"compiler": {"version": 23}}, "malformed"),
        ({"target": ""}, "malformed"),
        ({"target": "x" * 513}, "malformed"),
        ({"target": "a\nb"}, "malformed"),
        ({"flags": "-O3"}, "malformed"),
        ({"flags": [None]}, "malformed"),
        ({"flags": ["-g"] * 257}, "malformed"),
    ],
)
def test_capture_names_why_a_manifest_is_unusable(tmp_path, changes, reason):
    obj = write_object(tmp_path / "a.osdi", b"one")
    write_manifest(obj, {**build_document(), **changes})

    assert om.capture_build(str(obj), sha256_of(obj)) == unavailable(reason)


def test_capture_is_stale_once_the_object_is_rebuilt(tmp_path):
    obj = write_object(tmp_path / "a.osdi", b"one")
    write_manifest(obj)
    obj.write_bytes(b"two")

    assert om.capture_build(str(obj), sha256_of(obj)) == unavailable("digest_mismatch")


def test_capture_without_a_usable_sidecar_or_digest(tmp_path):
    obj = write_object(tmp_path / "a.osdi", b"one")
    assert om.capture_build(str(obj), sha256_of(obj)) == unavailable("no_manifest")
    sidecar = tmp_path / "a.osdi.build.json"
    sidecar.mkdir()
    assert om.capture_build(str(obj), sha256_of(obj)) == unavailable("unreadable")
    sidecar.rmdir()
    sidecar.symlink_to(sidecar.name)  # a link loop: `stat` itself fails
    assert om.capture_build(str(obj), sha256_of(obj)) == unavailable("unreadable")
    sidecar.unlink()
    write_manifest(obj)
    assert om.capture_build(str(obj), None) == unavailable("object_unhashed")


@pytest.mark.parametrize(
    "value",
    [
        "/usr/lib/openvaf",
        "/opt",
        "-I/home/user/include",
        "-I /srv/include",
        "-isystem/usr/include",
        "--sysroot=/opt/sysroot",
        "-DMODELS=/tmp/va",
        "built in /build/va",
        "@/tmp/response.txt",
        "~/models/a.va",
        "~builder/a.va",
        "C:\\tools\\openvaf.exe",
        "-LD:/sdk/lib",
        "\\\\server\\share",
        "file:///home/user/a.va",
    ],
)
@pytest.mark.parametrize("field", ["revision", "input", "build_id", "flags"])
def test_a_manifest_naming_a_host_path_is_refused_whole(tmp_path, field, value):
    obj = write_object(tmp_path / "a.osdi", b"one")
    document = build_document()
    if field == "revision":
        document["source"]["revision"] = value
    elif field == "input":
        document["source"]["inputs"][0]["name"] = value
    elif field == "build_id":
        document["compiler"]["build_id"] = value
    else:
        document["flags"] = [value]
    write_manifest(obj, document)

    assert om.capture_build(str(obj), sha256_of(obj)) == unavailable("host_path")


@pytest.mark.parametrize(
    "value",
    [
        "https://github.com/dwarning/VA-Models",
        "dwarning/VA-Models@6099b4e",
        "code/bsimcmg/vacode111",
        "sha256:" + SHA_A,
        "-I../include",
        "--target-cpu=generic",
        "-DRATIO=1/2",
        "$PDK_ROOT/libs.tech/verilog-a",
    ],
)
def test_portable_values_are_reported_verbatim(tmp_path, value):
    obj = write_object(tmp_path / "a.osdi", b"one")
    write_manifest(obj, build_document(flags=[value]))

    assert om.capture_build(str(obj), sha256_of(obj))["flags"] == [value]


def test_a_runner_reported_block_is_validated_again():
    assert om.reported_build(available(), SHA_A) == available()
    assert om.reported_build(None, SHA_A) == unavailable("not_reported")
    for raw in ("x", {}, {"status": "odd"}, {"status": "unavailable", "reason": []}):
        assert om.reported_build(raw, SHA_A) == unavailable("malformed")
    stale = unavailable("digest_mismatch")
    assert om.reported_build({**stale, "extra": "/tmp/x"}, SHA_A) == stale
    hostile = {**available(), "target": "/home/runner/x"}
    assert om.reported_build(hostile, SHA_A) == unavailable("host_path")
    assert om.reported_build(available(), None) == unavailable("object_unhashed")


# --- local reports -----------------------------------------------------------


def test_local_report_tells_two_builds_of_one_source_apart(tmp_path, monkeypatch):
    stub_ngspice(monkeypatch)
    release = write_object(tmp_path / "release" / "model.osdi", b"release build")
    debug = write_object(tmp_path / "debug" / "model.osdi", b"debug build")
    plain = write_object(tmp_path / "plain.osdi", b"unmanaged")
    write_manifest(release, build_document("compiler-1", ["-O3"]))
    write_manifest(debug, build_document("compiler-2", ["-O0", "-g"]))
    names = ["release/model.osdi", "plain.osdi", "debug/model.osdi"]

    report = sim.run_sim(str(write_request(tmp_path, names)), backend="local")

    entries = report["environment"]["osdi_preload"]
    assert [e["sha256"] for e in entries] == [
        sha256_of(release),
        sha256_of(plain),
        sha256_of(debug),
    ]
    first, unmanaged, second = (e["build"] for e in entries)
    assert first == available("compiler-1", ["-O3"])
    assert unmanaged == unavailable("no_manifest")
    assert second == available("compiler-2", ["-O0", "-g"])
    assert first["source"] == second["source"]
    assert str(tmp_path) not in json.dumps([first, second])
    assert report["status"] == "pass"


# --- staging -----------------------------------------------------------------


def _stage(tmp_path: Path, netlist: Path, osdi_preload: list[str], **kwargs):
    request = {"options": {"stage_model_inputs": True, "osdi_preload": osdi_preload}}
    return st.stage_sim_job(
        request,
        str(netlist),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend="batch",
        **kwargs,
    )


def test_staging_renames_each_sidecar_with_its_object(tmp_path):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    first = write_object(tmp_path / "a" / "model.osdi", b"first")
    second = write_object(tmp_path / "b" / "model.osdi", b"second")
    write_object(tmp_path / "bare.osdi", b"bare")
    sidecars = [
        write_manifest(first, build_document("one")),
        write_manifest(second, build_document("two")),
    ]

    job = _stage(
        tmp_path,
        netlist,
        ["a/model.osdi", "b/model.osdi", "a/model.osdi", "bare.osdi"],
    )

    assert job.request["options"]["osdi_preload"] == [
        "model.osdi",
        "inc1_model.osdi",
        "model.osdi",
        "bare.osdi",
    ]
    shipped = [a for a in job.model_assets if a.kind == "osdi_manifest"]
    assert [(a.name, a.field, a.sha256) for a in shipped] == [
        ("model.osdi.build.json", "options.osdi_preload[0]", sha256_of(sidecars[0])),
        (
            "inc1_model.osdi.build.json",
            "options.osdi_preload[1]",
            sha256_of(sidecars[1]),
        ),
    ]
    by_name = {f.staged_name: f for f in job.model_files}
    assert by_name["inc1_model.osdi.build.json"].local_path == str(sidecars[1])
    assert "bare.osdi.build.json" not in by_name


def test_staging_leaves_behind_a_sidecar_that_does_not_fit(tmp_path, monkeypatch):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "model.osdi", b"one")
    write_manifest(obj)
    monkeypatch.setattr(st, "MAX_STAGED_MODEL_FILES", 1)

    job = _stage(tmp_path, netlist, ["model.osdi"])

    assert [f.staged_name for f in job.model_files] == ["model.osdi"]


def test_staging_never_overwrites_a_name_that_is_already_taken(tmp_path):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    write_manifest(write_object(tmp_path / "model.osdi", b"one"))

    job = _stage(
        tmp_path,
        netlist,
        ["model.osdi"],
        reserved_names=("model.osdi.build.json",),
    )

    assert [f.staged_name for f in job.model_files] == ["model.osdi"]

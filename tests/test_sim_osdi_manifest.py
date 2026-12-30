"""Issue #12279: a report says how each loaded OSDI object was built.

An object's SHA-256 does not say which Verilog-A sources or compiler settings
produced it. A sidecar manifest, `<object>.build.json`, does, and every report
entry that names an object carries a `build` block read from it -- or an
explicit reason why the metadata is unavailable.

This module covers the manifest, local reports and staging; batch collection
is in `test_sim_osdi_manifest_batch.py`. No ngspice and no AWS.
"""

from __future__ import annotations

import hashlib
import json
import os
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
        "-Wl,-L/opt/pdk/lib",
        "-Wl,--as-needed,-L/opt/pdk/lib",
        "-Clink-arg=-L/opt/pdk/lib",
        "-isysroot/opt/sdk",
        "-iframework/Library/Frameworks",
        "+incdir+/opt/pdk/include",
        "+incdir+relative+/opt/private",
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
        "-iframework../Frameworks",
        "+incdir+models/include+../common",
        "--target-cpu=generic",
        "-Wl,-L../lib,-lm",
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
    for flag in (
        "-Wl,-L/opt/pdk/lib",
        "-iframework/Library/Frameworks",
        "+incdir+/opt/pdk",
    ):
        assert om.reported_build(available(flags=[flag]), SHA_A) == unavailable(
            "host_path"
        )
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
    assert [(a.name, a.field, a.source_sha256) for a in shipped] == [
        ("model.osdi.build.json", "options.osdi_preload[0]", sha256_of(sidecars[0])),
        (
            "inc1_model.osdi.build.json",
            "options.osdi_preload[1]",
            sha256_of(sidecars[1]),
        ),
    ]
    by_name = {f.staged_name: f for f in job.model_files}
    renamed = by_name["inc1_model.osdi.build.json"]
    assert renamed.local_path is None
    assert json.loads(renamed.content)["compiler"]["build_id"] == "two"
    assert shipped[1].to_json()["transform"] == "build-manifest-projection"
    assert shipped[1].sha256 == hashlib.sha256(renamed.content.encode()).hexdigest()
    assert "bare.osdi.build.json" not in by_name


_SECRET = "HOST-ONLY-DATA"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (_SECRET, "malformed"),
        ('{"token": "HOST-ONLY-DATA"}', "unsupported_schema"),
        (
            json.dumps(
                {"schema_version": 1, "object_sha256": SHA_B, "x": _SECRET},
            ),
            "digest_mismatch",
        ),
    ],
)
def test_staging_sends_only_the_reason_for_a_refused_sidecar(tmp_path, text, reason):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "model.osdi", b"one")
    target = write_object(tmp_path / "elsewhere" / "private", text.encode())
    obj.with_name("model.osdi.build.json").symlink_to(target)

    job = _stage(tmp_path, netlist, ["model.osdi"])

    staged = job.model_files[-1]
    assert staged.local_path is None
    assert _SECRET not in staged.content
    copy = write_object(tmp_path / "worker" / "model.osdi", b"one")
    copy.with_name(staged.staged_name).write_text(staged.content)
    assert om.capture_build(str(copy), sha256_of(copy)) == unavailable(reason)


def test_shared_projection_keeps_the_first_sidecars_digest(tmp_path):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "model.osdi", b"one")
    link = tmp_path / "alias.osdi"
    link.symlink_to(obj)
    first = write_manifest(obj)
    second = write_manifest(link)
    second.write_text(second.read_text() + "\n")

    job = _stage(tmp_path, netlist, [obj.name, link.name])

    (asset,) = [a for a in job.model_assets if a.kind == "osdi_manifest"]
    assert asset.field == "options.osdi_preload[0]"
    assert asset.source_path == str(first)
    assert asset.to_json()["source_sha256"] == sha256_of(first)


@pytest.mark.parametrize("oversized", [False, True])
def test_unmeasured_sidecar_has_unknown_source_digest(tmp_path, oversized):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "model.osdi", b"one")
    sidecar = tmp_path / "model.osdi.build.json"
    if oversized:
        sidecar.write_bytes(b"x" * 65537)
    else:
        sidecar.mkdir()

    job = _stage(tmp_path, netlist, [obj.name])

    entry = job.model_assets[-1].to_json()
    assert entry["source_sha256"] is None
    content = job.model_files[-1].content
    assert content is not None
    assert entry["sha256"] == hashlib.sha256(content.encode()).hexdigest()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires a FIFO")
def test_sidecar_fifo_is_rejected_before_reading(tmp_path, monkeypatch):
    blocking_modes = []
    fstat = os.fstat

    def check_descriptor(fd):
        blocking_modes.append(os.get_blocking(fd))
        return fstat(fd)

    obj = write_object(tmp_path / "model.osdi", b"one")
    sidecar = tmp_path / "model.osdi.build.json"
    os.mkfifo(sidecar)
    # Keep the test bounded even if a blocking open is reintroduced.
    writer = os.open(sidecar, os.O_RDWR | os.O_NONBLOCK)
    try:
        os.write(writer, b"invalid")
        monkeypatch.setattr(os, "fstat", check_descriptor)
        assert om.capture_build(str(obj), sha256_of(obj)) == unavailable("unreadable")
        assert blocking_modes == [False]
        assert os.read(writer, 7) == b"invalid"
    finally:
        os.close(writer)


def test_staging_sends_only_the_documented_fields(tmp_path):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "model.osdi", b"one")
    write_manifest(obj, {**build_document(), "builder_note": _SECRET})

    job = _stage(tmp_path, netlist, ["model.osdi"])

    staged = job.model_files[-1]
    assert _SECRET not in staged.content
    copy = write_object(tmp_path / "worker" / "model.osdi", b"one")
    copy.with_name(staged.staged_name).write_text(staged.content)
    assert om.capture_build(str(copy), sha256_of(copy)) == available()


@pytest.mark.parametrize("published_first", [True, False])
def test_one_run_stages_the_sidecar_it_first_read(tmp_path, published_first):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "model.osdi", b"one")
    sidecar = obj.with_name("model.osdi.build.json")
    if published_first:
        write_manifest(obj)

    with om.reading_from({}):
        first = _stage(tmp_path, netlist, ["model.osdi"])
        if published_first:
            sidecar.unlink()
        else:
            write_manifest(obj)
        second = _stage(tmp_path, netlist, ["model.osdi"])

    assert second.model_files == first.model_files
    assert second.model_assets == first.model_assets
    assert len(first.model_files) == (2 if published_first else 1)


def test_staging_keeps_a_link_apart_from_an_object_with_a_sidecar(tmp_path):
    netlist = write_object(tmp_path / "body.spice", b"R1 a b 1k\n")
    obj = write_object(tmp_path / "installed" / "model.osdi", b"one")
    write_manifest(obj)
    link = tmp_path / "linked" / "model.osdi"
    link.parent.mkdir()
    link.symlink_to(obj)
    names = ["installed/model.osdi", "linked/model.osdi"]

    for order in (names, names[::-1]):
        job = _stage(tmp_path, netlist, [*order, *order])

        staged = job.request["options"]["osdi_preload"]
        assert staged[0] != staged[1]
        assert staged[:2] == staged[2:]
        shipped = [a.name for a in job.model_assets if a.kind == "osdi_manifest"]
        assert shipped == [staged[order.index(names[0])] + ".build.json"]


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

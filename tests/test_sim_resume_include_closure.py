"""A transitive ``.include`` edit must invalidate partial resume state
(issue #8395).

The reporter's three-file divider: ``body.spice`` includes ``parts.inc``,
which includes ``load.inc``. Editing only ``load.inc`` used to leave the
shared resume fingerprint unchanged, so a partial local checkpoint or a
blocking shard map fed the old (passing) sample into a now-failing sweep.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import sim, sim_checkpoint
from klayout_tools import sim_batch as sb
from test_sim_batch_resume_harvest_run import _harvest_run_fixture

FIXTURES = Path(__file__).parent / "fixtures" / "sim_resume_include_closure"

needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice absent"
)

BODY = (
    "* transitive divider\n.param vdd=1.0\nVdd power 0 DC {vdd}\n"
    'R1 power out 1k\n.include "parts.inc"\nC1 out 0 1n\n'
)


def _write_divider(directory: Path, load_ohms: int = 1000) -> None:
    (directory / "body.spice").write_text(BODY)
    (directory / "parts.inc").write_text('.include "load.inc"\n')
    (directory / "load.inc").write_text(f"R2 out 0 {load_ohms}\n")


def _local_request(directory: Path) -> Path:
    request = {
        "backend": "local",
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 5u"},
        "corners": {"supply_v": {"vdd": [1.0, 1.2, 1.4]}},
        "measurements": [
            {
                "name": "vout",
                "unit": "V",
                "limits": {"min": 0.49},
                "spice": ".meas tran vout FIND v(out) AT=5u",
            }
        ],
        "options": {"timeout_s": 25, "max_workers": 1},
    }
    path = directory / "request.json"
    path.write_text(json.dumps(request, indent=2))
    return path


class _Interrupted(BaseException):
    """Stands in for the client dying right after its first checkpoint write."""


def _interrupt_after_first_record(monkeypatch) -> None:
    real = sim_checkpoint._Checkpoint.record

    def record(self, corner_id, report, engine_version):
        real(self, corner_id, report, engine_version)
        raise _Interrupted

    monkeypatch.setattr(sim_checkpoint._Checkpoint, "record", record)


def _vout(report: dict) -> list[float | None]:
    values = []
    for corner in report["corners"]:
        by_name = {m["name"]: m.get("value") for m in corner["measurements"]}
        values.append(by_name.get("vout"))
    return values


def _partial_checkpoint(tmp_path, monkeypatch, *, library=False) -> tuple[Path, Path]:
    _write_divider(tmp_path)
    if library:
        lib = tmp_path / "lib"
        lib.mkdir()
        (lib / "models.lib").write_text(".lib tt\n.include load.inc\n.endl tt\n")
        (tmp_path / "load.inc").rename(lib / "load.inc")
        (tmp_path / "body.spice").write_text(
            BODY.replace('.include "parts.inc"', f'.lib "{lib / "models.lib"}" tt')
        )
    request = _local_request(tmp_path)
    artifacts = tmp_path / "results"
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    checkpoint = json.loads((artifacts / "checkpoint.json").read_text())
    assert len(checkpoint["completed"]) == 1
    return request, artifacts


@needs_ngspice
@pytest.mark.parametrize("library", [False, True], ids=["include", "lib-section"])
def test_transitive_include_edit_invalidates_a_partial_local_checkpoint(
    tmp_path, monkeypatch, library
):
    request, artifacts = _partial_checkpoint(tmp_path, monkeypatch, library=library)
    leaf = tmp_path / "lib/load.inc" if library else tmp_path / "load.inc"
    leaf.write_text("R2 out 0 900\n")

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    fresh = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "fresh"))

    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert _vout(resumed) == pytest.approx([0.473684, 0.568421, 0.663158], abs=1e-5)
    if library:
        import hashlib

        hashes = [entry["sha256"] for entry in fresh["environment"]["netlist_closure"]]
        assert hashes == [
            hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (tmp_path / "body.spice", tmp_path / "lib/models.lib", leaf)
        ]
    assert _vout(resumed) == _vout(fresh)
    assert resumed["status"] == fresh["status"] == "fail"


@needs_ngspice
def test_host_include_edit_invalidates_a_partial_local_checkpoint(
    tmp_path, monkeypatch
):
    _write_divider(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    monkeypatch.setenv("MODEL", str(model))
    (model / "parts.inc").write_text('.include "load.inc"\n')
    (model / "load.inc").write_text("R2 out 0 2000\n")
    (tmp_path / "body.spice").write_text(
        BODY.replace('"parts.inc"', '"$MODEL/parts.inc"')
    )
    request = _local_request(tmp_path)
    artifacts = tmp_path / "results"
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    fresh = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "fresh"))
    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert _vout(resumed) == _vout(fresh)
    assert resumed["status"] == fresh["status"] == "fail"


@needs_ngspice
def test_unchanged_closure_still_resumes_without_touching_inputs(tmp_path, monkeypatch):
    request, artifacts = _partial_checkpoint(tmp_path, monkeypatch)
    before = {p.name: p.read_bytes() for p in (request, tmp_path / "body.spice")}

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == 1
    assert _vout(resumed) == pytest.approx([0.5, 0.6, 0.7], abs=1e-5)
    assert resumed["status"] == "pass"
    assert {p.name: p.read_bytes() for p in (request, tmp_path / "body.spice")} == (
        before
    )


@needs_ngspice
def test_missing_include_is_never_answered_from_recorded_measurements(
    tmp_path, monkeypatch
):
    request, artifacts = _partial_checkpoint(tmp_path, monkeypatch)
    (tmp_path / "load.inc").unlink()

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert 0.5 not in _vout(resumed)
    assert resumed["status"] != "pass"


@needs_ngspice
@pytest.mark.parametrize(
    ("fixture", "load_ohms", "resumed_corners"),
    [
        # Written by the pre-#8395 code with the 1 kOhm load; the include now
        # carries 900 Ohm, so its stored 0.500 V sample is stale.
        ("divider", 900, 0),
        # Pre-#8395 artifacts cannot prove their closure even when unchanged.
        ("divider", 1000, 0),
        # A deck without includes keeps its pre-#8395 fingerprint.
        ("no_include", None, 1),
    ],
)
def test_pre_change_checkpoints(tmp_path, fixture, load_ohms, resumed_corners):
    """A pre-#10329 record names no executable, so it would be rerun for
    that alone (test_sim_resume_engine_identity.py); each fixture is stamped
    with this run's to leave the fingerprint as the only thing under test."""
    _write_divider(tmp_path, load_ohms or 1000)
    if load_ohms is None:
        (tmp_path / "body.spice").write_text(
            BODY.replace('.include "parts.inc"', "R2 out 0 1000")
        )
    request = _local_request(tmp_path)
    artifacts = tmp_path / "results"
    artifacts.mkdir()
    shutil.copy(FIXTURES / f"{fixture}.checkpoint.json", artifacts / "checkpoint.json")
    document = json.loads((artifacts / "checkpoint.json").read_text())
    document["engine_identity"] = sim.local_engine_identity(
        sim._resolve_ngspice_binary({}, str(tmp_path))
    )
    (artifacts / "checkpoint.json").write_text(json.dumps(document))

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == resumed_corners
    expected = 0.473684 if load_ohms == 900 else 0.5
    assert _vout(resumed)[0] == pytest.approx(expected, abs=1e-5)


# --------------------------------------------------------------------------- #
# Blocking shard maps: `--resume` harvest and explicit `--attach`.
# --------------------------------------------------------------------------- #


def _partial_shard_map(tmp_path, monkeypatch, *, drop_request_sha256):
    """One collected shard, one unfinished, over a body with a two-level
    include closure; then only the second-level include changes."""
    _, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True, max_launch_attempts=2
    )
    body = tmp_path / "body.spice"
    body.write_text(body.read_text() + '.include "parts.inc"\n')
    (tmp_path / "parts.inc").write_text('.include "load.inc"\n')
    (tmp_path / "load.inc").write_text("R2 out 0 1000\n")
    first = run()
    assert first["status"] == "error"
    manifest = artifacts / sb.BATCH_SHARDS_FILENAME
    document = json.loads(manifest.read_text())
    assert [s["state"] for s in document["shards"]].count("collected") == 1
    if drop_request_sha256:
        document.pop("request_sha256", None)
        manifest.write_text(json.dumps(document))
    return run, manifest


@pytest.mark.parametrize("drop_request_sha256", [False, True])
@pytest.mark.parametrize("mode", ["resume", "attach"])
def test_transitive_include_edit_refuses_a_partial_shard_map(
    tmp_path, monkeypatch, mode, drop_request_sha256
):
    run, manifest = _partial_shard_map(
        tmp_path, monkeypatch, drop_request_sha256=drop_request_sha256
    )
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    kwargs = {"resume": True} if mode == "resume" else {"attach_job_id": str(manifest)}

    with pytest.raises(sim.SimError) as err:
        run(**kwargs)

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "different request" in str(err.value)


def test_unchanged_closure_still_harvests_a_partial_shard_map(tmp_path, monkeypatch):
    run, _ = _partial_shard_map(tmp_path, monkeypatch, drop_request_sha256=True)

    second = run(resume=True)

    assert second["environment"]["resume"]["resumed_corners"] == 2
    assert all(c["status"] == "pass" for c in second["corners"])


def test_pre_change_shard_map_with_includes_is_refused(tmp_path, monkeypatch):
    """A map whose fingerprint was computed without the closure (as every
    pre-#8395 map was) cannot prove its includes, even unchanged ones."""
    with monkeypatch.context() as patch:
        patch.setattr(sim_checkpoint, "offhost_closure_key", lambda *a, **k: [])
        run, _ = _partial_shard_map(tmp_path, monkeypatch, drop_request_sha256=False)

    with pytest.raises(sim.SimError) as err:
        run(resume=True)

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE


# --------------------------------------------------------------------------- #
# The closure key itself.
# --------------------------------------------------------------------------- #


def _key(tmp_path, request=None):
    return sim_checkpoint.netlist_closure_key(
        request or {}, str(tmp_path / "body.spice")
    )


def test_no_include_netlist_has_no_closure_key(tmp_path):
    (tmp_path / "body.spice").write_text("R1 a 0 1k\n")
    assert _key(tmp_path) == []


def test_include_vanishing_before_the_digest_read_is_keyed_unresolved(
    tmp_path, monkeypatch
):
    """A file found by the walk but gone at hash time must never become
    ``{"sha256": null}`` (which two runs would share)."""
    from klayout_tools import _digest

    _write_divider(tmp_path)
    monkeypatch.setattr(_digest, "sha256_file", lambda path: None)

    first, second = _key(tmp_path), _key(tmp_path)

    for key in (first, second):
        assert [set(e) for e in key] == [{"unresolved", "nonce"}]
    assert first != second


def test_closure_key_hashes_verified_bytes_without_paths(tmp_path):
    _write_divider(tmp_path)
    moved = tmp_path / "moved"
    moved.mkdir()
    _write_divider(moved)

    key = _key(tmp_path)

    assert [set(entry) for entry in key] == [{"sha256"}, {"sha256"}]
    assert _key(moved) == key
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    assert _key(tmp_path) != key


def test_off_host_targets_are_keyed_apart_from_verified_bytes(tmp_path):
    pdk = tmp_path / "pdk"
    request = {"models": {"pdk_root": str(pdk)}}
    body = tmp_path / "body.spice"
    body.write_text(f'.include "{pdk}/a.spice"\n')
    first = _key(tmp_path, request)
    body.write_text(f'.include "{pdk}/b.spice"\n')
    second = _key(tmp_path, request)

    assert [set(e) for e in first] == [{"host_resolved", "reason", "nonce"}]
    assert first[0]["host_resolved"] == f"{pdk}/a.spice"
    assert second != first
    assert all("sha256" not in entry for entry in first + second)


def test_off_host_unverified_target_never_matches_itself(tmp_path):
    """Its bytes cannot be read here, so an unchanged target string must not
    let a saved shard map or checkpoint stand in for it."""
    pdk = tmp_path / "pdk"
    (tmp_path / "body.spice").write_text(f'.include "{pdk}/a.spice"\n')
    request = {"models": {"pdk_root": str(pdk)}}

    assert _key(tmp_path, request) != _key(tmp_path, request)


def _pdk_deck(tmp_path, monkeypatch):
    pdk = tmp_path / "pdk"
    pdk.mkdir()
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    (pdk / "qualification.inc").write_text('.include "resistor.inc"\n')
    (pdk / "resistor.inc").write_text("R2 out 0 1000\n")
    (tmp_path / "body.spice").write_text(
        'R1 p out 1k\n.include "$PDK_ROOT/qualification.inc"\n'
    )
    return pdk


def _local_key(tmp_path):
    return sim_checkpoint.netlist_closure_key(
        {}, str(tmp_path / "body.spice"), local=True
    )


def test_local_key_hashes_the_pdk_root_file_and_its_transitive_closure(
    tmp_path, monkeypatch
):
    pdk = _pdk_deck(tmp_path, monkeypatch)
    key = _local_key(tmp_path)

    assert [set(e) for e in key] == [{"sha256"}, {"sha256"}]
    assert _local_key(tmp_path) == key  # unchanged: reusable
    (pdk / "qualification.inc").write_text('* edited\n.include "resistor.inc"\n')
    assert _local_key(tmp_path) != key
    (pdk / "qualification.inc").write_text('.include "resistor.inc"\n')
    assert _local_key(tmp_path) == key
    (pdk / "resistor.inc").write_text("R2 out 0 900\n")  # third level
    assert _local_key(tmp_path) != key


def test_local_key_never_matches_a_deleted_or_unset_pdk_root_target(
    tmp_path, monkeypatch
):
    pdk = _pdk_deck(tmp_path, monkeypatch)
    resolved = _local_key(tmp_path)
    (pdk / "qualification.inc").unlink()
    deleted = _local_key(tmp_path)
    monkeypatch.delenv("PDK_ROOT")
    unset = _local_key(tmp_path)

    for key in (deleted, unset):
        assert [set(e) for e in key] == [{"unresolved", "nonce"}]
        assert key != resolved
    assert _local_key(tmp_path) != unset


def test_unresolvable_closure_differs_from_every_resolved_one(tmp_path):
    _write_divider(tmp_path)
    resolved = _key(tmp_path)
    (tmp_path / "load.inc").unlink()

    unresolved = _key(tmp_path)

    assert [set(entry) for entry in unresolved] == [{"unresolved", "nonce"}]
    assert unresolved != resolved
    # Fail closed: an unverified closure never matches itself on a later run.
    assert _key(tmp_path) != unresolved


def _write_wide_divider(directory: Path, files: int, load_ohms: int = 1000) -> None:
    """``body.spice`` -> ``parts.inc`` -> ``files - 1`` one-comment files, then
    ``load.inc``: ``files`` distinct include files in total (`parts.inc`
    counted)."""
    (directory / "body.spice").write_text(BODY)
    fillers = [f"f{i}.inc" for i in range(files - 2)]
    for name in fillers:
        (directory / name).write_text("* empty\n")
    lines = "".join(f'.include "{n}"\n' for n in (*fillers, "load.inc"))
    (directory / "parts.inc").write_text(lines)
    (directory / "load.inc").write_text(f"R2 out 0 {load_ohms}\n")


@pytest.mark.parametrize("files", [64, 65, 70])
def test_closure_key_follows_the_chain_past_the_staging_cap(tmp_path, files):
    # Off-host staging refuses > MAX_STAGED_INCLUDES files; a local run reads
    # them all, so the key must still see a nested edit (issue #8395 review).
    _write_wide_divider(tmp_path, files)
    key = _key(tmp_path)
    assert len(key) == files and all(set(e) == {"sha256"} for e in key)
    assert _key(tmp_path) == key
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    assert _key(tmp_path) != key


def test_closure_key_follows_the_chain_past_an_absolute_lib_outside_pdk_root(
    tmp_path,
):
    _write_divider(tmp_path)
    models = tmp_path / "models"
    models.mkdir()
    (models / "m.lib").write_text(".lib tt\n.endl tt\n")
    body = tmp_path / "body.spice"
    body.write_text(BODY + f'.lib "{models}/m.lib" tt\n')
    key = _key(tmp_path)
    assert key and all(set(e) == {"sha256"} for e in key)
    assert _key(tmp_path) == key
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    assert _key(tmp_path) != key


def test_closure_key_follows_a_non_utf8_include_chain(tmp_path):
    _write_divider(tmp_path)
    (tmp_path / "parts.inc").write_bytes(b'* caf\xe9\n.include "load.inc"\n')
    key = _key(tmp_path)
    assert [set(e) for e in key] == [{"sha256"}, {"sha256"}]
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    assert _key(tmp_path) != key


def test_closure_key_sees_an_include_behind_a_utf8_bom(tmp_path):
    """``parts.inc`` opens with a BOM and a first-line include: read by
    ngspice 47, missed by the stager, so an edit to ``load.inc`` used to
    leave the local resume key unchanged."""
    (tmp_path / "body.spice").write_text(BODY)
    (tmp_path / "parts.inc").write_bytes(b'\xef\xbb\xbf.include "load.inc"\n')
    (tmp_path / "load.inc").write_text("R2 out 0 1000\n")

    key = _local_key(tmp_path)

    assert [set(e) for e in key] == [{"sha256"}, {"sha256"}]
    assert _local_key(tmp_path) == key
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    assert _local_key(tmp_path) != key


@needs_ngspice
@pytest.mark.parametrize("files", [64, 65])
def test_edit_past_the_staging_cap_never_resumes_stale_corners(
    tmp_path, monkeypatch, files
):
    _write_wide_divider(tmp_path, files)
    request = _local_request(tmp_path)
    artifacts = tmp_path / "results"
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    # Unchanged control: the saved corner is reused.
    control = tmp_path / "control"
    shutil.copytree(artifacts, control)
    kept = sim.run_sim(str(request), artifacts_dir=str(control), resume=True)
    assert kept["environment"]["resume"]["resumed_corners"] == 1
    assert kept["status"] == "pass"

    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    fresh = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "fresh"))
    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert _vout(resumed) == _vout(fresh)
    assert resumed["status"] == fresh["status"] == "fail"

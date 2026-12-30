"""``klt sta`` inputs named by ``artifact:<key>`` URI (issue #10185).

``def``, ``verilog`` and ``spef`` (string form and each map-form value) may
name an object in the artifact store instead of a file. Every case here runs
against the in-process fake broker of ``test_artifact_store.py`` and the
stubbed OpenROAD helpers of ``test_post_route_sta.py``: no network, no
credential, no ``openroad`` binary.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_artifact_inputs
from klayout_tools import artifact_objects as store
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_artifact_store import REPO, SECRET, _key, _sha
from test_artifact_store import broker as broker
from test_post_route_sta import (
    _EXTERNAL,
    _checkout,
    _setup_matrix_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sha256_of,
    _spef_text,
    _stub_openroad_matrix,
    _stub_openroad_success,
)
from test_sim_relocated_checkout import _repo
from test_sta_check_rerun import _commit_report, _verify

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

SPEF = _spef_text("clk").encode()
DEF = b"# stored routed def\n"
VERILOG = b"module top(input clk); endmodule\n"


def _put(fake, data: bytes) -> str:
    """Store ``data`` and return the ``artifact:`` URI a manifest entry would
    publish for it."""
    key = _key(REPO, _sha(data))
    fake.objects[key] = data
    return f"artifact:{key}"


def _uri(data: bytes) -> str:
    """The URI ``data`` would have, without storing it."""
    return f"artifact:{_key(REPO, _sha(data))}"


def _stored(uri: str) -> dict:
    return {"path": uri, "scope": "repo"}


def _copy(directory: Path, data: bytes, suffix: str) -> Path:
    """Where a run under ``directory`` keeps its fetched copy of ``data``."""
    return directory / ".klt" / "sta" / "artifact-inputs" / (_sha(data) + suffix)


def _watch_engine(monkeypatch) -> list[dict[str, tuple[str, str]]]:
    """Per OpenROAD session the installed stub answers: each ``read_*`` input
    the script names, with the sha256 it had on disk *when the engine was
    started*. Install after the stub."""
    sessions: list[dict[str, tuple[str, str]]] = []
    answer = subprocess.run

    def run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd[:1] == ["openroad"] and "-version" not in cmd:
            reads = {}
            for line in Path(cmd[5]).read_text(encoding="utf-8").splitlines():
                command, _, path = line.partition(" ")
                if command in ("read_def", "read_verilog", "read_spef"):
                    reads[command] = (path, _sha(Path(path).read_bytes()))
            sessions.append(reads)
        return answer(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return sessions


def _forbid_engine(monkeypatch) -> None:
    def boom(cmd, *args, **kwargs):
        raise AssertionError(f"openroad must not be started: {cmd}")

    patch_openroad_run(monkeypatch, boom)


def _fetches(fake) -> int:
    """Objects actually transferred (a presigned GET each)."""
    return sum(1 for method, _target, _body in fake.requests if method == "GET")


def _cli_error(capsys, request: str, *flags: str) -> str:
    assert main(["sta", request, "--format", "json", *flags]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert SECRET not in captured.err
    error = json.loads(captured.err)["error"]
    assert error["command"] == "sta"
    return error["message"]


# --------------------------------------------------------------------------- #
# A run fetches, verifies, then analyses
# --------------------------------------------------------------------------- #


def test_scalar_spef_uri_is_fetched_and_verified_before_the_engine_starts(
    broker, tmp_path, monkeypatch
):
    uri = _put(broker, SPEF)
    request = _setup_success_env(tmp_path, monkeypatch, spef=uri)
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    sessions = _watch_engine(monkeypatch)

    report = run_sta(request)

    assert report["schema_version"] == 2
    assert report["spef_path"] == _stored(uri)
    assert report["spef_content_hash"] == "sha256:" + _sha(SPEF)
    # A path-named input beside it keeps its ordinary identity.
    assert report["def_path"] == _EXTERNAL
    # The engine was handed the verified copy in the run's scratch directory.
    copy = _copy(tmp_path, SPEF, ".spef")
    assert [session["read_spef"] for session in sessions] == [(str(copy), _sha(SPEF))]
    assert copy.read_bytes() == SPEF
    assert _fetches(broker) == 1


def test_spef_map_mixes_uris_and_paths(broker, tmp_path, monkeypatch):
    uri = _put(broker, SPEF)
    request = _setup_matrix_env(
        tmp_path,
        monkeypatch,
        {"min": "min.spef", "nom": uri, "max": uri},
        corners=("tt_025C_1v80",),
    )
    _stub_openroad_matrix(monkeypatch)
    sessions = _watch_engine(monkeypatch)

    report = run_sta(request)

    assert report["spef_path"] is None
    by_axis = {entry["interconnect_corner"]: entry for entry in report["corners"]}
    assert list(by_axis) == ["min", "nom", "max"]
    assert by_axis["min"]["spef_path"] == _EXTERNAL
    assert by_axis["min"]["spef_content_hash"] == _sha256_of(tmp_path / "min.spef")
    for axis in ("nom", "max"):
        assert by_axis[axis]["spef_path"] == _stored(uri)
        assert by_axis[axis]["spef_content_hash"] == "sha256:" + _sha(SPEF)
    copy = str(_copy(tmp_path, SPEF, ".spef"))
    assert [session["read_spef"] for session in sessions] == [
        (str(tmp_path / "min.spef"), _sha((tmp_path / "min.spef").read_bytes())),
        (copy, _sha(SPEF)),
        (copy, _sha(SPEF)),
    ]
    # One object named under two corners is one transfer.
    assert _fetches(broker) == 1


def test_def_uri(broker, tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")
    uri = _put(broker, DEF)
    request = _setup_success_env(repo, monkeypatch, **{"def": uri})
    _stub_openroad_success(monkeypatch)
    sessions = _watch_engine(monkeypatch)

    report = run_sta(request)

    assert "request.def" not in capsys.readouterr().err
    assert report["def_path"] == _stored(uri)
    assert report["verilog_path"] is None
    assert report["provenance"]["input"] == {
        "content_hash": "sha256:" + _sha(DEF),
        "role": "layout",
    }
    copy = _copy(repo, DEF, ".def")
    assert [session["read_def"] for session in sessions] == [(str(copy), _sha(DEF))]
    # The copy's stem names the generated script, so it is the digest on
    # every run of this request -- never a per-run name.
    assert (repo / ".klt" / "sta" / f"sta_{_sha(DEF)}.tcl").is_file()


def test_verilog_uri(broker, tmp_path, monkeypatch):
    uri = _put(broker, VERILOG)
    request = _setup_verilog_success_env(tmp_path, monkeypatch, verilog=uri)
    _stub_openroad_success(monkeypatch)
    sessions = _watch_engine(monkeypatch)

    report = run_sta(request)

    assert report["verilog_path"] == _stored(uri)
    assert report["def_path"] is None
    assert report["provenance"]["input"] == {
        "content_hash": "sha256:" + _sha(VERILOG),
        "role": "netlist",
    }
    copy = _copy(tmp_path, VERILOG, ".v")
    assert [s["read_verilog"] for s in sessions] == [(str(copy), _sha(VERILOG))]


def test_report_names_the_uri_never_the_scratch_copy(broker, tmp_path, monkeypatch):
    """Inside a repository the scratch copy has a repo-relative path of its
    own (``flows/.klt/sta/artifact-inputs/...``). It is never the identity."""
    _root, flows = _checkout(tmp_path)
    def_uri, spef_uri = _put(broker, DEF), _put(broker, SPEF)
    request = _setup_success_env(flows, monkeypatch, spef=spef_uri, **{"def": def_uri})
    copy = _copy(flows, SPEF, ".spef")
    _stub_openroad_success(
        monkeypatch,
        spef_check=(1, 1, 1, 1),
        spef_reader_warnings=[f"[WARNING STA-1650] {copy} line 12, net n not found."],
    )

    report = run_sta(request)

    assert report["def_path"] == _stored(def_uri)
    assert report["spef_path"] == _stored(spef_uri)
    # An engine diagnostic that quotes the copy is scrubbed to the URI too.
    assert report["spef_annotation"]["reader_warning_sample"] == [
        f"[WARNING STA-1650] {spef_uri} line 12, net n not found."
    ]
    assert "artifact-inputs" not in json.dumps(report)


def test_engine_error_quoting_the_copy_names_the_uri(broker, tmp_path, monkeypatch):
    uri = _put(broker, DEF)
    request = _setup_success_env(tmp_path, monkeypatch, **{"def": uri})
    copy = _copy(tmp_path, DEF, ".def")

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef\n")
        return fake_completed(
            returncode=1, stderr=f"[ERROR ODB-0421] DEF parser error in {copy}\n"
        )

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(PostRouteStaError) as excinfo:
        run_sta(request)

    assert f"DEF parser error in {uri}" in str(excinfo.value)
    assert str(copy) not in str(excinfo.value)


def test_text_format_prints_the_uri(broker, tmp_path, monkeypatch, capsys):
    def_uri, spef_uri = _put(broker, DEF), _put(broker, SPEF)
    request = _setup_success_env(
        tmp_path, monkeypatch, spef=spef_uri, **{"def": def_uri}
    )
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))

    assert main(["sta", request, "--format", "text"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert f"def_path: {def_uri}" in lines
    assert f"spef_path: {spef_uri}" in lines


def test_every_run_fetches_again(broker, tmp_path, monkeypatch):
    """Nothing is reused across runs: a copy an earlier run left -- here one
    edited since -- is replaced by freshly verified bytes."""
    uri = _put(broker, SPEF)
    request = _setup_success_env(tmp_path, monkeypatch, spef=uri)
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    run_sta(request)
    copy = _copy(tmp_path, SPEF, ".spef")
    copy.write_bytes(b"edited after the run\n")

    report = run_sta(request)

    assert report["spef_content_hash"] == "sha256:" + _sha(SPEF)
    assert copy.read_bytes() == SPEF
    assert _fetches(broker) == 2


# --------------------------------------------------------------------------- #
# No verified bytes, no run
# --------------------------------------------------------------------------- #


def _corrupt(fake) -> None:
    fake.corrupt = True


def _wrong_key(fake) -> None:
    fake.wrong_key = True


def _refuse(fake) -> None:
    fake.refuse["get"] = (403, "forbidden", "repo not allowed")


@pytest.mark.parametrize(
    ("spoil", "code", "detail"),
    [
        (_corrupt, "hash_mismatch", "fetched bytes fail hash mismatch"),
        (_wrong_key, "key_mismatch", "does not name the requested digest"),
        (_refuse, "broker_refused", "forbidden: repo not allowed"),
    ],
    ids=["corrupted_bytes", "wrong_key", "refusal"],
)
def test_unverifiable_object_stops_before_the_engine(
    broker, tmp_path, monkeypatch, capsys, spoil, code, detail
):
    uri = _put(broker, SPEF)
    spoil(broker)
    request = _setup_success_env(tmp_path, monkeypatch, spef=uri)
    _forbid_engine(monkeypatch)

    message = _cli_error(capsys, request)

    assert message.startswith(f"request.spef: cannot use {uri} ({code}): ")
    assert detail in message
    # Nothing unverified is left where a later run or a person could read it.
    assert not _copy(tmp_path, SPEF, ".spef").exists()


def test_unknown_key_stops_before_the_engine(broker, tmp_path, monkeypatch, capsys):
    uri = _uri(b"never stored\n")
    request = _setup_success_env(tmp_path, monkeypatch, spef=uri)
    _forbid_engine(monkeypatch)

    message = _cli_error(capsys, request)

    assert message.startswith(f"request.spef: cannot use {uri} (broker_refused): ")
    assert "not_found" in message


def test_broker_unset_never_falls_back_to_a_local_file(tmp_path, monkeypatch, capsys):
    """A file whose relative name spells the URI exactly is still not read."""
    monkeypatch.delenv(store.ENV_BROKER, raising=False)
    uri = _uri(SPEF)
    decoy = tmp_path / uri
    decoy.parent.mkdir(parents=True)
    decoy.write_bytes(SPEF)
    request = _setup_success_env(tmp_path, monkeypatch, spef=uri)
    _forbid_engine(monkeypatch)

    message = _cli_error(capsys, request)

    assert message.startswith(f"request.spef: cannot use {uri} (broker_unconfigured): ")
    assert store.ENV_BROKER in message


@pytest.mark.parametrize(
    "value",
    ["artifact:", "artifact:/evidence/x", "artifact:evidence/acme__widgets/ab/short"],
    ids=["no_key", "leading_slash", "no_digest"],
)
def test_malformed_uri_is_a_request_error(broker, tmp_path, monkeypatch, capsys, value):
    request = _setup_success_env(tmp_path, monkeypatch, spef=value)
    _forbid_engine(monkeypatch)

    message = _cli_error(capsys, request)

    assert message.startswith(f"request.spef: cannot use {value} (invalid_manifest): ")
    # Refused on its shape alone: the broker is not asked about it.
    assert broker.requests == []
    assert not (tmp_path / ".klt").exists()


def test_unwritable_scratch_copy_is_an_error_envelope(
    broker, tmp_path, monkeypatch, capsys
):
    uri = _put(broker, SPEF)
    request = _setup_success_env(tmp_path, monkeypatch, spef=uri)
    blocked = tmp_path / ".klt" / "sta" / "artifact-inputs"
    blocked.parent.mkdir(parents=True)
    blocked.write_text("a file where the copies' directory has to go\n")
    _forbid_engine(monkeypatch)

    message = _cli_error(capsys, request)

    assert message.startswith(
        f"request.spef: could not write the fetched copy of {uri}: "
    )


@pytest.mark.parametrize(
    ("field", "overrides"),
    [
        ("request.def", {"def": "URI"}),
        ("request.spef", {"spef": "URI"}),
        ("request.spef.max", {"spef": {"min": "min.spef", "max": "URI"}}),
    ],
    ids=["def", "spef", "spef_map_entry"],
)
def test_failure_names_the_request_field(
    broker, tmp_path, monkeypatch, capsys, field, overrides
):
    uri = _uri(b"never stored\n")
    (tmp_path / "min.spef").write_text(_spef_text(), encoding="utf-8")
    overrides = json.loads(json.dumps(overrides).replace("URI", uri))
    request = _setup_success_env(tmp_path, monkeypatch, **overrides)
    _forbid_engine(monkeypatch)

    assert _cli_error(capsys, request).startswith(f"{field}: cannot use {uri} (")


def test_failure_names_request_verilog(broker, tmp_path, monkeypatch, capsys):
    uri = _uri(b"never stored\n")
    request = _setup_verilog_success_env(tmp_path, monkeypatch, verilog=uri)
    _forbid_engine(monkeypatch)

    message = _cli_error(capsys, request)

    assert message.startswith(f"request.verilog: cannot use {uri} (broker_refused): ")


# --------------------------------------------------------------------------- #
# A request with no stored input is untouched
# --------------------------------------------------------------------------- #


def test_plain_paths_never_consult_the_broker(tmp_path, monkeypatch, capsys):
    """With no ``artifact:`` value the broker is not read from the
    environment, let alone contacted -- run and ``--check`` alike."""
    monkeypatch.delenv(store.ENV_BROKER, raising=False)

    def boom(*args, **kwargs):
        raise AssertionError("the artifact broker must not be consulted")

    monkeypatch.setattr("klayout_tools.artifact_verify.resolve_broker", boom)
    monkeypatch.setattr("klayout_tools.artifact_objects.target_for_uri", boom)
    monkeypatch.setattr("klayout_tools.artifact_objects.fetch_to", boom)
    (tmp_path / "top.spef").write_text(_spef_text(), encoding="utf-8")
    request = _setup_success_env(tmp_path, monkeypatch, spef="top.spef")
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))

    report = _commit_report(tmp_path, capsys, request)
    code, out = _verify(capsys, request, report)

    assert code == 0 and out["status"] == "match"
    assert json.loads(Path(report).read_text(encoding="utf-8"))["spef_path"] == (
        _EXTERNAL
    )
    assert not (tmp_path / ".klt" / "sta" / "artifact-inputs").exists()


def test_sta_does_not_load_the_artifact_client_until_a_uri_needs_it():
    probe = (
        "import sys\n"
        "import klayout_tools.post_route_sta_verify\n"
        "from klayout_tools._sta_artifact_inputs import names_stored_object\n"
        "assert names_stored_object('def', 'flows/top.def') is False\n"
        "loaded = sorted(m for m in sys.modules if 'klayout_tools.artifact' in m)\n"
        "assert not loaded, loaded\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_uri_prefix_is_the_manifest_scheme():
    assert _sta_artifact_inputs._URI_PREFIX == f"{store.URI_SCHEME}:"


def test_a_file_named_like_a_uri_is_reachable_by_an_explicit_path(
    tmp_path, monkeypatch
):
    """Only the leading ``artifact:`` makes a value a URI: ``./artifact:x``
    and an absolute path are ordinary paths."""
    odd = tmp_path / "artifact:top.spef"
    odd.write_text(_spef_text(), encoding="utf-8")
    request = _setup_success_env(
        tmp_path, monkeypatch, spef=os.path.join(".", odd.name)
    )
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))

    report = run_sta(request)

    assert report["spef_path"] == _EXTERNAL
    assert report["spef_content_hash"] == _sha256_of(odd)

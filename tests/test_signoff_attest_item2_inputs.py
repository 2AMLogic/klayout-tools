"""``klt signoff --attest 2`` inventory ``inputs`` (issue #5724)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools._provenance import layout_geometry_digest, sha256_file
from klayout_tools.cli import main
from klayout_tools.signoff import input_set_digest
from klayout_tools.signoff_attest import AttestationError, render_envelope
from klayout_tools.signoff_attest_stream import (
    build_stream_attestation,
    check_stream_attestation,
)
from test_signoff_attest_item2 import _GENERATOR, _PASS, _bind, _hash, _stream


def _inputs_repo(tmp_path) -> tuple[Path, str]:
    repo, stream = _stream(tmp_path)
    (repo / "tools").mkdir()
    (repo / "tools" / "gen.py").write_text("print(1)\n")
    (repo / "tools" / "cells.json").write_text("{}\n")
    return repo, stream


def _inv(repo: Path, **fields) -> str:
    path = repo / "evidence" / "item2-inv.json"
    doc = {"schema_version": 1, "kind": "t1-attestation-inventory", "t1_item": 2}
    path.write_text(json.dumps({**doc, **fields}))
    return str(path)


def test_inputs_pinned_as_sorted_input_checks_after_builtins_before_audit(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py", "tools/cells.json"], checks=[_PASS])
    env = build_stream_attestation(stream, inventory_path=inv)
    checks = env["attestation"]["checks"]
    assert env["status"] == "pass"
    assert [c["role"] for c in checks] == ["layout"] * 3 + ["input"] * 2 + ["audit"]
    pins = [c for c in checks if c["role"] == "input"]
    assert [c["path"] for c in pins] == ["tools/cells.json", "tools/gen.py"]
    assert all(c["passed"] and c["content_hash"].startswith("sha256:") for c in pins)
    assert env["attestation"]["check_count"] == 6


def test_inputs_without_checks_accepted_neither_refused(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    env = build_stream_attestation(
        stream, inventory_path=_inv(repo, inputs=["tools/gen.py"])
    )
    assert env["status"] == "pass" and env["attestation"]["check_count"] == 4
    with pytest.raises(AttestationError, match="'checks'.*'inputs'"):
        build_stream_attestation(stream, inventory_path=_inv(repo))


def test_missing_input_fails_the_envelope_and_exit_3(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gone.py"])
    env = build_stream_attestation(stream, inventory_path=inv)
    assert env["status"] == "fail"
    pin = env["attestation"]["checks"][-1]
    assert pin["passed"] is False and pin["content_hash"] is None
    code = main(
        ["signoff", "--attest", "2", "--input", stream, "--inventory", inv]
        + ["--format", "json"]
    )
    assert code == 3


def test_binding_is_role_tagged_set_digest_over_stream_and_inputs(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py", "tools/cells.json"])
    env = build_stream_attestation(stream, inventory_path=inv)
    binding = env["provenance"]["input"]
    assert "path" not in binding
    members = binding["paths"]
    assert [(m["path"]["path"], m["role"]) for m in members] == [
        ("layout/top.gds", "stream"),
        ("tools/cells.json", "input"),
        ("tools/gen.py", "input"),
    ]
    assert binding["content_hash"] == input_set_digest(
        (m["path"]["path"], m["content_hash"]) for m in members
    )
    assert _bind(repo, env)["status"] == "met"


@pytest.mark.parametrize(
    "inputs",
    [[], ["tools/gen.py", "tools/gen.py"], ["tools/./gen.py", "tools/gen.py"]]
    + [["layout/top.gds"], ["/etc/passwd"], ["../outside.py"], "tools/gen.py"],
)
def test_malformed_inputs_refused(tmp_path, inputs):
    repo, stream = _inputs_repo(tmp_path)
    with pytest.raises(AttestationError):
        build_stream_attestation(stream, inventory_path=_inv(repo, inputs=inputs))


def test_symlinked_input_refused(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    (repo / "tools" / "link.py").symlink_to(repo / "tools" / "gen.py")
    with pytest.raises(AttestationError, match="symlink"):
        build_stream_attestation(
            stream, inventory_path=_inv(repo, inputs=["tools/link.py"])
        )


def test_editing_only_an_input_grades_the_item_stale(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    env = build_stream_attestation(
        stream, inventory_path=_inv(repo, inputs=["tools/gen.py"])
    )
    assert _bind(repo, env)["status"] == "met"
    (repo / "tools" / "gen.py").write_text("print(2)\n")
    item = _bind(repo, env)
    assert item["status"] == "unmet" and item["reason"] == "stale_evidence"
    members = item["detail"]["artifact_binding"]["members"]
    assert {m["path"]["path"]: m["status"] for m in members} == {
        "layout/top.gds": "verified",
        "tools/gen.py": "stale",
    }


def test_check_reports_drift_on_edited_input_even_when_commands_local_only(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"], checks=[{**_PASS, "local_only": True}])
    committed = repo / "evidence" / "item2.json"
    committed.write_text(
        render_envelope(build_stream_attestation(stream, inventory_path=inv))
    )
    assert (
        check_stream_attestation(stream, str(committed), inventory_path=inv)["status"]
        == "match"
    )
    (repo / "tools" / "gen.py").write_text("print(2)\n")
    drift = check_stream_attestation(stream, str(committed), inventory_path=inv)
    assert drift["status"] != "match"


def test_inputs_compose_with_multi_stream(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    other = Path(stream).with_name("other.gds")
    other.write_bytes(Path(stream).read_bytes())
    inv = _inv(repo, inputs=["tools/gen.py"])
    env = build_stream_attestation([stream, str(other)], inventory_path=inv)
    roles = [
        (m["path"]["path"], m["role"]) for m in env["provenance"]["input"]["paths"]
    ]
    assert roles == [
        ("layout/other.gds", "stream"),
        ("layout/top.gds", "stream"),
        ("tools/gen.py", "input"),
    ]
    assert _bind(repo, env)["status"] == "met"
    with pytest.raises(AttestationError):  # a second stream may not be an input
        build_stream_attestation(
            [stream, str(other)],
            inventory_path=_inv(repo, inputs=["layout/other.gds"]),
        )


def test_inputs_compose_with_regeneration_claim_against_the_set_digest(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"], checks=[_PASS])
    digest = _hash(build_stream_attestation(stream, inventory_path=inv))
    env = build_stream_attestation(
        stream,
        inventory_path=inv,
        generator=_GENERATOR,
        regenerated_hash=digest,
        hash_kind="bytes",
    )
    assert env["provenance"]["regeneration"]["regenerated_hash"] == digest
    assert _bind(repo, env)["status"] == "met"
    committed = repo / "evidence" / "item2.json"
    committed.write_text(render_envelope(env))
    result = check_stream_attestation(stream, str(committed), inventory_path=inv)
    assert result["status"] == "match"


def test_inputs_refuse_geometry_regeneration_hash(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"])
    digest = layout_geometry_digest(stream)
    assert digest is not None

    with pytest.raises(AttestationError, match="set binding.*--hash-kind bytes"):
        build_stream_attestation(
            stream,
            inventory_path=inv,
            generator=_GENERATOR,
            regenerated_hash=digest,
            hash_kind="geometry",
        )


def test_cli_refuses_geometry_hash_with_inputs_and_checks(tmp_path, capsys):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"], checks=[_PASS])
    digest = layout_geometry_digest(stream)
    assert digest is not None
    output = repo / "evidence" / "layout.json"

    code = main(
        [
            "signoff",
            "--attest",
            "2",
            "--input",
            stream,
            "--inventory",
            inv,
            "--generator",
            _GENERATOR,
            "--regenerated-hash",
            digest,
            "--hash-kind",
            "geometry",
            "--output",
            str(output),
            "--format",
            "json",
        ]
    )

    assert code == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert not output.exists()
    error = json.loads(stderr)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "signoff"
    assert "set binding" in error["error"]["message"]


def test_checks_only_inventory_allows_geometry_regeneration_hash(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, checks=[_PASS])
    digest = layout_geometry_digest(stream)
    assert digest is not None

    env = build_stream_attestation(
        stream,
        inventory_path=inv,
        generator=_GENERATOR,
        regenerated_hash=digest,
        hash_kind="geometry",
    )

    assert env["provenance"]["regeneration"]["hash_kind"] == "geometry"
    assert _bind(repo, env)["status"] == "met"


def _bare_stream_hash(stream: str) -> str:
    return f"sha256:{sha256_file(stream)}"


def _set_digest(stream: str, inv: str) -> str:
    return _hash(build_stream_attestation(stream, inventory_path=inv))


def test_check_reports_input_drift_for_a_valid_committed_claim(tmp_path, capsys):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"])
    digest = _set_digest(stream, inv)
    committed = repo / "evidence" / "layout.json"
    args = ["signoff", "--attest", "2", "--input", stream, "--inventory", inv]
    claim = ["--generator", _GENERATOR, "--regenerated-hash", digest]
    assert main([*args, *claim, "--output", str(committed)]) == 0
    capsys.readouterr()

    (repo / "tools" / "gen.py").write_text("print(2)\n")
    check = [*args, "--check", str(committed), "--format", "json"]
    assert main(check) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "drifted"
    changes = {entry["field"]: entry for entry in report["drift"]}
    assert changes["provenance.input.content_hash"]["committed"] == digest
    assert "provenance.input.paths.1.content_hash" in changes
    assert report["fresh"]["provenance"]["regeneration"]["regenerated_hash"] == digest

    # Retyping that digest makes a claim about the current inputs.
    assert main([*check, *claim]) == 1
    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert digest in error
    assert changes["provenance.input.content_hash"]["fresh"] in error


def test_cli_refuses_bare_stream_hash_with_inputs(tmp_path, capsys):
    """Issue #9285: the grader compares a ``bytes`` claim against the set
    digest, so a bare stream hash could only ever grade ``stale_artifact`` --
    refuse it where the geometry sibling (#6382) is refused, before any
    envelope is written."""
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"], checks=[_PASS])
    bare, digest = _bare_stream_hash(stream), _set_digest(stream, inv)
    assert bare != digest
    output = repo / "evidence" / "layout.json"
    capsys.readouterr()

    code = main(
        [
            "signoff",
            "--attest",
            "2",
            "--input",
            stream,
            "--inventory",
            inv,
            "--generator",
            _GENERATOR,
            "--regenerated-hash",
            bare,
            "--output",
            str(output),
            "--format",
            "json",
        ]
    )

    assert code == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert not output.exists()
    message = json.loads(stderr)["error"]["message"]
    assert bare in message and digest in message
    assert "provenance.input.content_hash" in message


def test_cli_set_digest_still_attests_with_inputs(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"])
    digest = _set_digest(stream, inv)
    output = repo / "evidence" / "layout.json"

    code = main(
        [
            "signoff",
            "--attest",
            "2",
            "--input",
            stream,
            "--inventory",
            inv,
            "--generator",
            _GENERATOR,
            "--regenerated-hash",
            digest,
            "--output",
            str(output),
            "--format",
            "json",
        ]
    )

    assert code == 0
    envelope = json.loads(output.read_text())
    assert envelope["provenance"]["input"]["content_hash"] == digest
    assert envelope["provenance"]["regeneration"]["regenerated_hash"] == digest


def _legacy_envelope(repo: Path, stream: str, inv: str) -> Path:
    """An envelope attested with the bare stream hash before the refusal
    existed (issue #9285): a valid one with only its stored
    ``provenance.regeneration.regenerated_hash`` replaced."""
    legacy = build_stream_attestation(
        stream,
        inventory_path=inv,
        generator=_GENERATOR,
        regenerated_hash=_set_digest(stream, inv),
    )
    legacy["provenance"]["regeneration"]["regenerated_hash"] = _bare_stream_hash(stream)
    committed = repo / "evidence" / "item2.json"
    committed.write_text(render_envelope(legacy))
    return committed


@pytest.mark.parametrize("explicit", [True, False], ids=["explicit", "adopted"])
def test_check_refuses_bare_stream_hash_with_inputs(tmp_path, capsys, explicit):
    """``--check`` with the bare stream hash given explicitly, and a flag-free
    ``--check`` that adopts it from the committed claim (issue #5572): both
    used to report ``match`` on an envelope that can only grade
    ``stale_artifact``."""
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, inputs=["tools/gen.py"])
    committed = _legacy_envelope(repo, stream, inv)
    before = committed.read_bytes()
    claim = (
        ["--generator", _GENERATOR, "--regenerated-hash", _bare_stream_hash(stream)]
        if explicit
        else []
    )
    capsys.readouterr()

    code = main(
        [
            "signoff",
            "--attest",
            "2",
            "--input",
            stream,
            "--inventory",
            inv,
            *claim,
            "--check",
            str(committed),
            "--format",
            "json",
        ]
    )

    assert code == 1
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    message = json.loads(stderr)["error"]["message"]
    assert _bare_stream_hash(stream) in message
    assert _set_digest(stream, inv) in message
    assert committed.read_bytes() == before


@pytest.mark.parametrize("inventory", [None, {"checks": [_PASS]}])
def test_bare_stream_hash_still_accepted_without_inputs(tmp_path, inventory):
    repo, stream = _inputs_repo(tmp_path)
    inv = _inv(repo, **inventory) if inventory else None
    bare = _bare_stream_hash(stream)

    env = build_stream_attestation(
        stream,
        inventory_path=inv,
        generator=_GENERATOR,
        regenerated_hash=bare,
    )

    assert env["provenance"]["regeneration"]["regenerated_hash"] == bare
    assert _bind(repo, env)["status"] == "met"


def test_claim_free_attestation_with_inputs_is_unchanged(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    env = build_stream_attestation(
        stream, inventory_path=_inv(repo, inputs=["tools/gen.py"])
    )

    assert "regeneration" not in env["provenance"]
    assert _bind(repo, env)["status"] == "met"


def test_no_inputs_envelope_is_unchanged(tmp_path):
    repo, stream = _inputs_repo(tmp_path)
    plain = build_stream_attestation(stream)
    with_inv = build_stream_attestation(
        stream, inventory_path=_inv(repo, checks=[_PASS])
    )
    assert plain["provenance"]["input"]["path"] == {
        "path": "layout/top.gds",
        "scope": "repo",
    }
    assert with_inv["provenance"]["input"] == plain["provenance"]["input"]
    assert all(c["role"] != "input" for c in with_inv["attestation"]["checks"])

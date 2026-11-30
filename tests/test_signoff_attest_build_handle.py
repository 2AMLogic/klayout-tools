"""``klt signoff --attest`` provenance carries the build handle (issue #8347).

Both producers -- item 2 (``--input STREAM``) and the inventory-driven items
-- write ``provenance.klt_git_commit`` / ``klt_reinstall_spec`` from the same
``_provenance._klt_build_handle()`` every report envelope uses, ``null`` when
it recovers none. ``--check`` against evidence committed before the fields
existed (or minted under another commit) stays ``match``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import _provenance, build_identity
from klayout_tools.cli import main
from klayout_tools.signoff_attest import build_attestation, render_envelope
from klayout_tools.signoff_attest_stream import build_stream_attestation

_SHA = "a" * 40
_SPEC = f"klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@{_SHA}"
_HANDLE_KEYS = ("klt_git_commit", "klt_reinstall_spec")
_OK = [sys.executable, "-c", "import sys; sys.exit(0)"]
_PINS = {
    "pdk": {"name": "sky130A", "revision": "0fe599b2afb6708d281543108caf8310912f54af"},
    "tools": {"ngspice": "42"},
}


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    for d in ("layout", "tb", "attest", "evidence"):
        (repo / d).mkdir()
    return repo


def _gds(repo: Path) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 2000))
    path = repo / "layout" / "top.gds"
    layout.write(str(path))
    return str(path)


def _inventory(repo: Path) -> str:
    (repo / "tb" / "a.spice").write_text("* a\n")
    inv = repo / "attest" / "item9.json"
    inv.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "t1-attestation-inventory",
                "t1_item": 9,
                "pins": _PINS,
                "testbenches": [{"path": "tb/a.spice", "cold_start": {"argv": _OK}}],
            }
        )
    )
    return str(inv)


def _producers(repo: Path):
    stream, inv = _gds(repo), _inventory(repo)
    return {
        "item2": (lambda: build_stream_attestation(stream), ["--input", stream], "2"),
        "item9": (lambda: build_attestation(9, inv), ["--inventory", inv], "9"),
    }


def _handle(monkeypatch, value):
    monkeypatch.setattr(_provenance, "_klt_build_handle", lambda: value)


@pytest.mark.parametrize("producer", ["item2", "item9"])
@pytest.mark.parametrize("handle", [(_SHA, _SPEC), (_SHA, None), (None, None)])
def test_producer_writes_the_shared_build_handle(
    tmp_path, monkeypatch, producer, handle
):
    _handle(monkeypatch, handle)
    build, _args, _item = _producers(_repo(tmp_path))[producer]

    prov = build()["provenance"]

    assert (prov["klt_git_commit"], prov["klt_reinstall_spec"]) == handle
    # Same key order as the shared report block (_provenance.py, #4412).
    keys = list(prov)
    assert keys[: keys.index("klayout_version") + 1] == [
        "klt_version",
        "klt_git_commit",
        "klt_reinstall_spec",
        "klayout_version",
    ]


@pytest.mark.parametrize("producer", ["item2", "item9"])
def test_unknown_build_identity_is_null_not_fabricated(tmp_path, monkeypatch, producer):
    # A tarball install: no build record, no checkout -> no commit at all.
    unknown = {"git_commit": None, "git_tag": None, "dirty": None, "is_release": None}
    monkeypatch.setattr(build_identity, "identity", lambda: unknown)
    build, _args, _item = _producers(_repo(tmp_path))[producer]

    envelope = build()  # producers run _self_check; a null handle must pass it

    assert envelope["status"] == "pass"
    assert all(envelope["provenance"][k] is None for k in _HANDLE_KEYS)


@pytest.mark.parametrize("producer", ["item2", "item9"])
def test_cli_json_carries_the_real_build_handle(tmp_path, capsys, producer):
    _build, args, item = _producers(_repo(tmp_path))[producer]
    capsys.readouterr()

    rc = main(["signoff", "--attest", item, *args, "--format", "json"])

    assert rc == 0
    prov = json.loads(capsys.readouterr().out)["provenance"]
    expected = _provenance._klt_build_handle()
    assert (prov["klt_git_commit"], prov["klt_reinstall_spec"]) == expected


def _commit(repo: Path, envelope: dict, edit) -> Path:
    edit(envelope["provenance"])
    out = repo / "evidence" / "attestation.json"
    out.write_text(render_envelope(envelope))
    return out


def _drop(prov):
    for key in _HANDLE_KEYS:
        del prov[key]


def _other_commit(prov):
    prov["klt_git_commit"] = "b" * 40
    prov["klt_reinstall_spec"] = None


@pytest.mark.parametrize("producer", ["item2", "item9"])
@pytest.mark.parametrize("edit", [_drop, _other_commit], ids=["historical", "other"])
@pytest.mark.parametrize("flag", [[], ["--require-build-match"]])
def test_check_ignores_build_handle_differences(
    tmp_path, monkeypatch, capsys, producer, edit, flag
):
    _handle(monkeypatch, (_SHA, _SPEC))
    repo = _repo(tmp_path)
    build, args, item = _producers(repo)[producer]
    committed = _commit(repo, build(), edit)
    capsys.readouterr()

    rc = main(
        ["signoff", "--attest", item, *args, "--check", str(committed), *flag]
        + ["--format", "json"]
    )

    result = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["build_drift"]["state"] == "current"

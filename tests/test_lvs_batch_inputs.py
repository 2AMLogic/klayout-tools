"""``klt lvs --backend batch``: the collected report is the local one (issue
#10076, review of PR #10080).

Split from ``tests/test_lvs_batch.py`` (the 500-line ratchet), whose executing
``repo`` / ``fake`` fixtures this shares. Each case here is an input the
batch route used to accept, return or replay differently from a local run:

* a pin-order library's ``.include`` closure -- uploaded, and its returned
  records checked against the archive;
* the deck binding of the returned report;
* ``--check --rerun`` of an unchanged batch report;
* the request-relative spelling of ``layout.def_pins``;
* request validation, which must say what the local parser says;
* ``--progress`` / ``--no-progress``, which reach the runner.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import lvs_batch as lb
from klayout_tools.evidence_canonicalize import canonicalize
from lvs_batch_support import LIBRARY, git
from test_lvs import _make_fake_pdk_library
from test_lvs_batch import (
    _batch,
    _doc,
    _local,
    _run,
    _sha256,
    _without_remote,
)
from test_lvs_batch import fake as fake
from test_lvs_batch import repo as repo
from test_lvs_batch_refusals import _batch_inline, _variant

EXTRA = "* shared cells\n.subckt mylib__unused X\n.ends\n"


def _commit(repo: Path, message: str, *paths: str) -> None:
    git(repo, "add", *paths)
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", message)


def _include_library(repo: Path, *, track_extra: bool = True) -> None:
    """``mylib.spice`` now ``.include``s ``extra.spice`` (tracked unless
    ``track_extra`` is false), so the pin-order library has a closure."""
    (repo / "extra.spice").write_text(EXTRA)
    (repo / "mylib.spice").write_text(".include extra.spice\n" + LIBRARY)
    _commit(repo, "include", "mylib.spice", *(["extra.spice"] if track_extra else []))


def _tamper(fake, edit) -> None:
    """Have the runner answer with its report passed through ``edit``."""
    real_execute = fake._execute

    def _tampered() -> None:
        real_execute()
        report = json.loads(fake.outputs["report.json"])
        edit(report)
        fake.outputs["report.json"] = json.dumps(report)

    fake._execute = _tampered


# --------------------------------------------------------------------------- #
# A pin-order library's include closure
# --------------------------------------------------------------------------- #


def test_included_library_file_is_uploaded_and_the_report_is_the_local_one(
    repo, fake, capsys
) -> None:
    """The closure a local run pins is the closure the runner reads: the
    include is in the upload, and the collected report equals the local one
    (its ``includes`` record included)."""
    _include_library(repo)
    local_rc, local = _run(capsys, _local(repo))
    assert local_rc == 0
    (include,) = local["provenance"]["pin_order_sources"][0]["includes"]
    assert include["sha256"] == _sha256(repo / "extra.spice")

    rc, batch = _run(capsys, _batch(repo))

    assert rc == 0, batch
    assert _without_remote(batch) == local
    assert fake.runner_requests[-1]["reference"]["pin_order_files"] == ["mylib.spice"]


def test_included_file_left_out_of_the_upload_is_refused(repo, fake, capsys) -> None:
    """``--batch-exclude`` of a file the library includes would give the
    runner a ``not_found`` include and a verdict over a smaller library."""
    _include_library(repo)
    rc, error = _run(capsys, _batch(repo, "--batch-exclude", "extra.spice"))
    assert rc == 1
    message = error["error"]["message"]
    assert "pin-order include of mylib.spice extra.spice" in message
    assert "left out of the upload" in message
    assert fake.calls == []


def test_untracked_included_file_is_refused(repo, fake, capsys) -> None:
    _include_library(repo, track_extra=False)
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert "pin-order include of mylib.spice" in error["error"]["message"]
    assert "not tracked by git" in error["error"]["message"]
    assert fake.calls == []


def test_included_record_with_a_wrong_digest_is_refused(repo, fake, capsys) -> None:
    _include_library(repo)
    _tamper(
        fake,
        lambda r: r["provenance"]["pin_order_sources"][0]["includes"][0].update(
            sha256="0" * 64
        ),
    )
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert error["error"]["input_mismatches"] == [
        "provenance.pin_order_sources[0].includes[0].sha256 is not the digest "
        "of the staged extra.spice"
    ]


def test_missing_include_record_is_refused(repo, fake, capsys) -> None:
    """A report that drops (or never read) a staged include describes a
    smaller library than the one uploaded."""
    _include_library(repo)
    _tamper(fake, lambda r: r["provenance"]["pin_order_sources"][0].pop("includes"))
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["input_mismatches"] == [
        "provenance.pin_order_sources[0].includes has no record of the staged "
        "include extra.spice"
    ]


def test_include_record_naming_an_unstaged_file_is_refused(repo, fake, capsys) -> None:
    _include_library(repo)
    (repo / "other.spice").write_text(EXTRA)
    _commit(repo, "other", "other.spice")

    def _swap(report: dict) -> None:
        record = report["provenance"]["pin_order_sources"][0]["includes"][0]
        record["path"] = record["path"].replace("extra.spice", "other.spice")

    _tamper(fake, _swap)
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["input_mismatches"] == [
        "provenance.pin_order_sources[0].includes[0] names no include the "
        "staged library pulls in",
        "provenance.pin_order_sources[0].includes has no record of the staged "
        "include extra.spice",
    ]


# --------------------------------------------------------------------------- #
# The deck binding
# --------------------------------------------------------------------------- #


def test_report_without_its_deck_binding_is_refused(repo, fake, capsys) -> None:
    """``klt lvs --check`` re-hashes the deck only from ``provenance.deck``;
    a report without it would be graded with the deck unverified."""
    out = repo / "lvs-report.json"
    _tamper(fake, lambda r: r["provenance"].pop("deck"))
    rc, error = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 1
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert error["error"]["input_mismatches"] == [
        "provenance.deck.name is None, not the requested deck 'sky130'",
        "provenance.deck.content_hash is absent",
    ]
    assert not out.exists()


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (
            lambda deck: deck.update(name="gf180mcu"),
            "provenance.deck.name is 'gf180mcu', not the requested deck 'sky130'",
        ),
        (
            lambda deck: deck.pop("content_hash"),
            "provenance.deck.content_hash is absent",
        ),
    ],
    ids=["other-deck", "no-hash"],
)
def test_incomplete_or_foreign_deck_binding_is_refused(
    repo, fake, capsys, edit, problem
) -> None:
    _tamper(fake, lambda r: edit(r["provenance"]["deck"]))
    rc, error = _run(capsys, _batch(repo))
    assert rc == 1
    assert error["error"]["input_mismatches"] == [problem]


def test_layout_deck_is_required_before_any_s3_write(repo, fake, capsys) -> None:
    rc, error = _run(capsys, _batch_inline(_variant(repo, layout={"deck": None})))
    assert rc == 1
    assert error["error"]["message"] == (
        "request.layout.deck is required when layout.file is given"
    )
    assert fake.calls == []


# --------------------------------------------------------------------------- #
# Replay of a batch report
# --------------------------------------------------------------------------- #


def test_unchanged_batch_report_replays_clean(repo, fake, capsys, monkeypatch) -> None:
    """``environment.remote`` is where the compare ran, never what it
    compared: a local replay of an unchanged report must not call it drift.
    A replay resolves the request's relative paths from the cwd, so it runs
    from the checkout the request was written for."""
    monkeypatch.chdir(repo)
    out = repo / "lvs-report.json"
    rc, report = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 0
    assert "remote" in report["environment"]

    rc, replay = _run(
        capsys, ["lvs", "--check", str(out), "--rerun", "--format", "json"]
    )

    assert rc == 0, replay
    assert replay["status"] == "match"
    assert replay["drift"] == []


def test_canonical_view_of_a_batch_report_is_the_local_one(repo, fake, capsys) -> None:
    """``klt evidence canonicalize --kind lvs`` -- the committable view --
    reads the same pairing ``--rerun`` does, so a batch report and a local run
    of the same request canonicalize alike."""
    _, local = _run(capsys, _local(repo))
    _, batch = _run(capsys, _batch(repo))
    assert "remote" in batch["environment"]
    assert canonicalize(batch, "lvs") == canonicalize(local, "lvs")


def test_replay_still_reports_real_drift_on_a_batch_report(
    repo, fake, capsys, monkeypatch
) -> None:
    monkeypatch.chdir(repo)
    out = repo / "lvs-report.json"
    rc, _ = _run(capsys, _batch(repo, "-o", str(out)))
    assert rc == 0
    with (repo / "layout" / "pads.gds").open("ab") as handle:
        handle.write(b"edited after the compare")

    rc, replay = _run(
        capsys, ["lvs", "--check", str(out), "--rerun", "--format", "json"]
    )

    assert rc == 3, replay
    assert replay["status"] == "drifted"
    assert [entry["field"] for entry in replay["drift"]] == [
        "environment.layout_sha256",
        "provenance.input.content_hash",
    ]


# --------------------------------------------------------------------------- #
# Request-relative spelling of layout.def_pins
# --------------------------------------------------------------------------- #

DEF = (
    "VERSION 5.8 ;\nDESIGN top ;\nPINS 8 ;\n"
    + "".join(
        f" - {pin} + NET {pin} + DIRECTION INOUT ;\n"
        for pin in ("a0", "a1", "a2", "y0", "y1", "y2", "VGND", "VPWR")
    )
    + "END PINS\nEND DESIGN\n"
)


def _design_request(repo: Path) -> Path:
    """Keep the LEF one directory above the request and the DEF beside it."""
    design = repo / "design"
    design.mkdir()
    for name in ("layout", "ref.v", "mylib.spice"):
        git(repo, "mv", name, f"design/{name}")
    (design / "top.def").write_text(DEF)
    body = json.loads(_doc(repo).read_text())
    body["layout"]["def_pins"] = "top.def"
    body["layout"]["abstract_cell_lef"] = "../mylib.lef"
    path = design / "lvs.json"
    path.write_text(json.dumps(body))
    _commit(repo, "design", "design")
    return path


def test_replay_preserves_request_relative_def_and_parent_lef(
    repo, fake, capsys, monkeypatch
) -> None:
    """Replay must find the DEF and reproduce the cell's resolved LEF path."""
    doc = _design_request(repo)
    monkeypatch.chdir(repo / "design")
    local_out, batch_out = (
        repo / "design" / "local.json",
        repo / "design" / "batch.json",
    )
    local_rc, local = _run(
        capsys, ["lvs", str(doc), "--format", "json", "-o", str(local_out)]
    )
    assert local_rc == 0, local
    assert local["def_pins"] == "top.def"
    assert local["abstracted_cells"][0]["lef_path"] == str(doc.parent / "../mylib.lef")

    rc, batch = _run(
        capsys,
        [
            "lvs",
            str(doc),
            "--backend",
            "batch",
            "--format",
            "json",
            "-o",
            str(batch_out),
        ],
    )

    assert fake.runner_requests[-1]["layout"]["def_pins"] == "design/top.def"
    assert rc == local_rc
    assert batch["def_pins"] == "top.def"
    assert _without_remote(batch) == local
    rc, replay = _run(
        capsys, ["lvs", "--check", str(batch_out), "--rerun", "--format", "json"]
    )
    assert rc == 0, replay


# --------------------------------------------------------------------------- #
# Request validation says what the local parser says
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "changes",
    [
        {"reference": "ref.v"},
        {"reference": {"netlist": None}},
        {"reference": {"pin_order_files": "mylib.spice"}},
        {"reference": {"pin_order_files": []}},
        {"reference": {"pin_order_files": None}},
        {"options": {"runset_timeout_s": 1}},
        {"options": {"klayout_binary": "/usr/bin/klayout"}},
        {"options": {"abstract_cell_name_binding": False}},
    ],
    ids=[
        "string-reference",
        "no-netlist",
        "bare-pin-order-string",
        "empty-pin-order",
        "no-pin-source",
        "runset-timeout",
        "runset-binary",
        "runset-name-binding",
    ],
)
def test_request_errors_are_the_local_ones(repo, fake, capsys, changes) -> None:
    """A structured request error naming the field, from this host and before
    any S3 write -- not a traceback, and not a clean verdict."""
    variant = _variant(repo, **changes)
    local_rc, local = _run(capsys, ["lvs", variant, "--format", "json"])
    assert local_rc == 1

    rc, error = _run(capsys, _batch_inline(variant))

    assert rc == 1
    assert error["error"]["message"] == local["error"]["message"]
    assert "no local fallback" not in error["error"]["message"]
    assert fake.calls == []


# --------------------------------------------------------------------------- #
# --progress reaches the runner
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("flag", "switch"),
    [(None, ""), ("--progress", " --progress"), ("--no-progress", " --no-progress")],
)
def test_explicit_progress_is_forwarded_to_the_runner(
    repo, fake, capsys, flag, switch
) -> None:
    rc, _ = _run(capsys, _batch(repo, *([flag] if flag else [])))
    assert rc == 0
    command = f"klt lvs {lb.BATCH_REQUEST_FILENAME} --format json{switch}"
    assert command in fake.job_json["cmd"]
    assert f"{command} --" not in fake.job_json["cmd"]


def test_pin_order_file_uses_local_path_normalization(repo, fake, capsys) -> None:
    doc = _variant(
        repo, reference={"pin_order_files": [" mylib.spice ", "mylib.spice"]}
    )
    local_rc, local = _run(capsys, ["lvs", doc, "--format", "json"])
    rc, batch = _run(capsys, _batch_inline(doc))
    assert rc == local_rc == 0
    assert _without_remote(batch) == local
    assert fake.runner_requests[-1]["reference"]["pin_order_files"] == ["mylib.spice"]


@pytest.fixture
def pdk_libs(tmp_path, monkeypatch):
    root = _make_fake_pdk_library(tmp_path, "sky130A", "pads", LIBRARY)
    _make_fake_pdk_library(tmp_path, "sky130A", "macros", EXTRA)
    monkeypatch.setenv("PDK_ROOT", root)
    return Path(root) / "sky130A" / "libs.ref"


@pytest.mark.parametrize("explicit", [None, ["mylib.spice"]], ids=["pdk", "mixed"])
def test_pdk_library_bytes_are_verifiable_on_collection_host(
    repo, fake, capsys, pdk_libs, explicit
) -> None:
    doc = _variant(
        repo,
        reference={
            "pdk": "sky130A",
            "library": [" pads ", "macros"],
            "pin_order_files": explicit,
        },
    )
    out = repo / "report.json"
    rc, report = _run(capsys, _batch_inline(doc, "-o", str(out)))
    assert rc == 0, report
    check = ["lvs", "--check", str(out), "--format", "json"]
    assert _run(capsys, check)[0] == 0
    (pdk_libs / "macros/spice/macros.spice").write_text("* changed macro library")
    rc, checked = _run(capsys, check)
    assert rc == 3
    assert [c["field"] for c in checked["checks"] if not c["match"]] == [
        "provenance.pin_order_sources[1].sha256"
    ]


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: p.pop("pin_order_sources"),
        lambda p: p["pin_order_sources"].pop(1),
        lambda p: p["pin_order_sources"][1].update(library="pads"),
        lambda p: p["pin_order_sources"][1].pop("sha256"),
        lambda p: p["pin_order_sources"][1].update(sha256="invalid"),
        lambda p: p["pin_order_sources"][1].pop("path"),
        lambda p: p["pin_order_sources"][1].update(
            path={"path": None, "scope": "external"}
        ),
        lambda p: p["pin_order_sources"][1].update(path="$PDK_ROOT/"),
    ],
    ids=[
        "no-sources",
        "missing-library",
        "other-library",
        "missing-hash",
        "invalid-hash",
        "missing-path",
        "redacted-path",
        "empty-pdk-token",
    ],
)
@pytest.mark.parametrize("explicit", [None, ["mylib.spice"]], ids=["pdk", "mixed"])
def test_incomplete_pdk_library_evidence_is_refused(
    repo, fake, capsys, pdk_libs, edit, explicit
) -> None:
    doc = _variant(
        repo,
        reference={
            "pdk": "sky130A",
            "library": ["pads", "macros"],
            "pin_order_files": explicit,
        },
    )
    _tamper(fake, lambda report: edit(report["provenance"]))
    out = repo / "report.json"
    rc, error = _run(capsys, _batch_inline(doc, "-o", str(out)))
    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert any("macros" in problem for problem in error["error"]["input_mismatches"])
    assert not out.exists()

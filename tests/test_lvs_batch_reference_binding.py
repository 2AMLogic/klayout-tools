"""What binds a ``klt lvs --backend batch`` report of a standalone SPICE
reference (issue #12180) to what was submitted: the netlist check reads the
archived bytes and refuses card boundaries the run would read differently,
conversion evidence of the wrong shape is refused, and a ``reference.deck``
that steers the reader is recorded, checked and replayed.

Shares the fixtures of ``tests/test_lvs_batch_spice_reference.py``.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import jsonschema
import pytest

from klayout_tools import lvs_batch as lb
from klayout_tools.lvs_batch_reference import ambiguous_break
from lvs_batch_support import git
from test_lvs_batch import _matches_local, _run
from test_lvs_batch_attach import _launched_id, _writes
from test_lvs_batch_attach import fake as fake
from test_lvs_batch_inputs import _commit, _tamper
from test_lvs_batch_spice_reference import FORMS, _argv, _batch, _checkout, _netlist
from test_lvs_device_provenance import _make_metal_resistor_layout

# --------------------------------------------------------------------------- #
# The check reads the uploaded bytes, not the checkout
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", FORMS)
def test_netlist_edited_while_the_tree_is_archived_is_refused(
    tmp_path, fake, capsys, monkeypatch, form
) -> None:
    repo = tmp_path / "repo"
    doc = _checkout(repo, form)
    build = lb.build_tarball

    def _save_then_build(*args) -> None:
        (repo / "ref.spice").write_text(".include cells.spice\n" + _netlist(form))
        build(*args)

    monkeypatch.setattr(lb, "build_tarball", _save_then_build)

    rc, error = _run(capsys, _batch(doc, "--submit-only"))

    assert rc == 1, error
    assert ".include cells.spice" in error["error"]["message"]
    assert _writes(fake, 0) == []


def test_attach_refuses_a_submitted_netlist_that_reads_a_file(
    tmp_path, fake, capsys, monkeypatch
) -> None:
    netlist = ".include cells.spice\n" + _netlist("plain-element")
    doc = _checkout(tmp_path / "repo", "plain-element", netlist=netlist)
    with monkeypatch.context() as patched:
        # A job from a client that did not check the archive.
        patched.setattr(lb, "refuse_included_netlist", lambda *args: None)
        rc, _ = _run(capsys, _batch(doc, "--submit-only"))
    assert rc == 0
    out = doc.parent / "lvs-report.json"

    rc, error = _run(
        capsys, _batch(doc, "--attach", _launched_id(fake), "-o", str(out))
    )

    assert rc == 1, error
    assert ".include cells.spice" in error["error"]["message"]
    assert not out.exists()


# The converter ends a card at these; the reader does not.
_STRAY_BREAKS = ("\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")


@pytest.mark.parametrize("hidden", [".include cells.spice", "X9 out nc my_fuse"])
@pytest.mark.parametrize("form", FORMS)
def test_card_hidden_behind_a_page_break_is_refused_before_upload(
    tmp_path, fake, capsys, form, hidden
) -> None:
    netlist = f"* note\f{hidden}\n" + _netlist(form)
    doc = _checkout(tmp_path / "repo", form, netlist=netlist)

    rc, error = _run(capsys, _batch(doc))

    assert rc == 1, error
    assert "U+000C on line 1" in error["error"]["message"]
    assert fake.calls == []


@pytest.mark.parametrize("stray", _STRAY_BREAKS)
def test_every_break_the_reader_does_not_share_is_found(tmp_path, stray) -> None:
    path = tmp_path / "ref.spice"
    data = f"* title\n* note{stray}R1 a b 1\n".encode()
    for written in (data, gzip.compress(data)):
        path.write_bytes(written)
        assert ambiguous_break(str(path)) == f"U+{ord(stray):04X} on line 2"


def test_crlf_netlist_submits_and_matches(tmp_path, fake, capsys) -> None:
    netlist = _netlist("plain-element").replace("\n", "\r\n")
    doc = _checkout(tmp_path / "repo", "plain-element", netlist=netlist)

    rc, report = _run(capsys, _batch(doc))

    assert rc == 0, report
    assert report["status"] == "match"


# --------------------------------------------------------------------------- #
# Conversion evidence of the wrong shape
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("recorded", [["subckt-call"], "subckt-call", None, {}])
@pytest.mark.parametrize("form", FORMS)
def test_malformed_reference_conversion_is_refused_without_a_verdict(
    tmp_path, fake, capsys, form, recorded
) -> None:
    repo = tmp_path / "repo"
    doc = _checkout(repo, form)
    out = repo / "lvs-report.json"
    _tamper(fake, lambda report: report.update(reference_conversion=recorded))

    rc, error = _run(capsys, _batch(doc, "-o", str(out)))

    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert any(
        p.startswith("reference_conversion") for p in error["error"]["input_mismatches"]
    )
    assert not out.exists()


# --------------------------------------------------------------------------- #
# A reference deck that decides the verdict
# --------------------------------------------------------------------------- #


def _metal_checkout(root: Path, form: str) -> Path:
    """A drawn sky130 metal-1 resistor against an ``R`` card that only the
    ``sky130`` reference deck classes as the extraction does."""
    root.mkdir()
    _make_metal_resistor_layout(68).write(str(root / "res.gds"))
    (root / "ref.spice").write_text(
        ".SUBCKT RES RA RB\nR1 RA RB 0.72 sky130_fd_pr__res_generic_m1\n.ENDS\n"
    )
    reference = {"netlist": "ref.spice", "top": "RES", "deck": "sky130"}
    if form != "omitted":
        reference["form"] = form
    layout = {"file": "res.gds", "deck": "sky130", "top": "RES"}
    doc = root / "lvs.json"
    doc.write_text(json.dumps({"layout": layout, "reference": reference}))
    git(root, "init", "-q")
    _commit(root, "res", "-A")
    return doc


@pytest.mark.parametrize("form", ["omitted", "plain-element"])
def test_reference_deck_is_recorded_and_replayed(tmp_path, fake, capsys, form) -> None:
    repo = tmp_path / "repo"
    doc = _metal_checkout(repo, form)
    out = repo / "lvs-report.json"
    local_rc, local = _run(capsys, _argv(doc))

    rc, report = _run(capsys, _batch(doc, "-o", str(out)))

    assert (local_rc, rc) == (0, 0), report
    assert _matches_local(report, local)
    assert report["reference_conversion"] == {"form": "plain-element", "deck": "sky130"}
    schema = Path(__file__).parents[1] / "docs/schemas/lvs-response.schema.json"
    jsonschema.validate(report, json.loads(schema.read_text()))
    rc, check = _run(
        capsys, ["lvs", "--check", str(out), "--rerun", "--format", "json"]
    )
    assert rc == 0, check

    # The deck is what decides the match: the same bytes without it mismatch.
    request = json.loads(doc.read_text())
    del request["reference"]["deck"]
    doc.write_text(json.dumps(request))
    rc, without = _run(capsys, _argv(doc))
    assert rc == 3, without


def test_report_that_does_not_record_the_reference_deck_is_refused(
    tmp_path, fake, capsys
) -> None:
    repo = tmp_path / "repo"
    doc = _metal_checkout(repo, "plain-element")
    out = repo / "lvs-report.json"
    _tamper(fake, lambda report: report.pop("reference_conversion"))

    rc, error = _run(capsys, _batch(doc, "-o", str(out)))

    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert any(
        p.startswith("reference_conversion.deck")
        for p in error["error"]["input_mismatches"]
    )
    assert not out.exists()

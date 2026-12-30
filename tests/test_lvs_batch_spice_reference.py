"""``klt lvs --backend batch`` against a standalone device-level SPICE
reference (issue #12180): ``"subckt-call"``, explicit ``"plain-element"`` and
the omitted form.

Hermetic, sharing the executing fake of ``tests/test_lvs_batch_attach.py``:
the runner half is the real ``klt lvs`` compare over the uploaded tree. The
fixture is one gf180mcu eFuse, which a reference can spell as a plain ``R``
card or as a subcircuit ``X`` call.
"""

from __future__ import annotations

import gzip
import json
import tarfile
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import lvs_batch as lb
from klayout_tools.lvs_batch_reference import file_directives
from lvs_batch_support import git
from test_lvs_batch import _matches_local, _run, _sha256
from test_lvs_batch_attach import _launched_id, _writes
from test_lvs_batch_attach import fake as fake
from test_lvs_batch_inputs import _commit, _tamper
from test_lvs_gf180mcu_efuse import _write

FORMS = ("omitted", "plain-element", "subckt-call")
DEVICE_MAP = {"my_fuse": {"kind": "resistor", "class": "efuse"}}
#: ``(the one card of a clean reference, a second device that is not drawn)``.
_PLAIN = (
    "R1 in out 50 efuse L=1.26U W=0.18U",
    "R2 out nc 50 efuse L=1.26U W=0.18U",
)
_CALL = ("X1 in out my_fuse l=1.26u w=0.18u", "X2 out nc my_fuse l=1.26u w=0.18u")


def _netlist(form: str, *, mismatch: bool = False) -> str:
    card, extra = _CALL if form == "subckt-call" else _PLAIN
    cards = [card, *([extra] if mismatch else [])]
    return "\n".join([".SUBCKT TOP in out", *cards, ".ENDS", ""])


def _request(form: str, **reference) -> dict:
    fields: dict = {"netlist": "ref.spice", "top": "TOP"}
    if form != "omitted":
        fields["form"] = form
    if form == "subckt-call":
        fields.update(deck="gf180mcu", device_map=DEVICE_MAP)
    return {
        "layout": {"file": "fuse.gds", "deck": "gf180mcu", "top": "TOP"},
        "reference": {**fields, **reference},
    }


def _checkout(
    root: Path, form: str, *, netlist: str | None = None, mismatch: bool = False
) -> Path:
    """A committed checkout; returns its request document."""
    root.mkdir()
    _write(root, "fuse", [{"x": 0.0, "names": ("in", "out")}])
    text = netlist if netlist is not None else _netlist(form, mismatch=mismatch)
    (root / "ref.spice").write_text(text)
    doc = root / "lvs.json"
    doc.write_text(json.dumps(_request(form)))
    git(root, "init", "-q")
    _commit(root, "fuse", "-A")
    return doc


def _argv(doc: Path, *extra: str) -> list[str]:
    return ["lvs", str(doc), "--format", "json", *extra]


def _batch(doc: Path, *extra: str) -> list[str]:
    return _argv(doc, "--backend", "batch", *extra)


# --------------------------------------------------------------------------- #
# Parity and binding
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("mismatch", "expected_rc"), [(False, 0), (True, 3)])
@pytest.mark.parametrize("form", FORMS)
def test_batch_report_matches_local(
    tmp_path, fake, capsys, form, mismatch, expected_rc
) -> None:
    doc = _checkout(tmp_path / "repo", form, mismatch=mismatch)
    local_rc, local = _run(capsys, _argv(doc))
    assert fake.calls == []

    batch_rc, batch = _run(capsys, _batch(doc))

    assert (local_rc, batch_rc) == (expected_rc, expected_rc), batch
    assert _matches_local(batch, local)
    assert batch["status"] == ("mismatch" if mismatch else "match")
    conversion = batch.get("reference_conversion")
    if form == "subckt-call":
        # The requested mapping is what resolved `my_fuse`, and it is recorded.
        assert conversion == {
            "form": "subckt-call",
            "deck": "gf180mcu",
            "device_map": DEVICE_MAP,
        }
        assert [c["class"] for c in batch["reference_parameter_coverage"]] == [
            c["class"] for c in local["reference_parameter_coverage"]
        ]
    else:
        assert conversion is None


@pytest.mark.parametrize("collect", ["wait", "attach"])
@pytest.mark.parametrize("form", FORMS)
def test_report_binds_the_callers_inputs_and_check_sees_an_edit(
    tmp_path, fake, capsys, form, collect
) -> None:
    repo = tmp_path / "repo"
    doc = _checkout(repo, form)
    out = repo / "lvs-report.json"
    if collect == "wait":
        rc, report = _run(capsys, _batch(doc, "-o", str(out)))
    else:
        rc, payload = _run(capsys, _batch(doc, "--submit-only"))
        assert rc == 0 and payload["status"] == "submitted"
        job_id = _launched_id(fake)
        since = len(fake.calls)
        rc, report = _run(capsys, _batch(doc, "--attach", job_id, "-o", str(out)))
        assert _writes(fake, since) == []

    assert rc == 0, report
    digest = _sha256(repo / "ref.spice")
    assert report["provenance"]["input"]["content_hash"] == (
        f"sha256:{_sha256(repo / 'fuse.gds')}"
    )
    assert report["provenance"]["deck"]["name"] == "gf180mcu"
    assert report["provenance"]["pdk"] is None
    assert "pin_order_sources" not in report["provenance"]
    assert report["layout"] == {"path": "fuse.gds", "scope": "repo"}
    assert report["reference"] == {"path": "ref.spice", "scope": "repo"}
    assert report["environment"]["reference_sha256"] == digest
    assert report["environment"]["reference_netlist_closure"] == [
        {"path": "ref.spice", "scope": "repo", "sha256": digest}
    ]

    check_argv = ["lvs", "--check", str(out), "--format", "json"]
    rc, check = _run(capsys, check_argv)
    assert rc == 0, check
    with (repo / "ref.spice").open("a") as handle:
        handle.write("* edited\n")
    rc, check = _run(capsys, check_argv)
    assert rc == 3, check


@pytest.mark.parametrize("form", FORMS)
def test_pin_order_fields_are_ignored_as_a_local_run_ignores_them(
    tmp_path, fake, capsys, form
) -> None:
    """A SPICE reference reads no pin-order source, so the fields are left out
    of the runner request and no PDK is asked for. The files they name are
    not specially excluded: a tracked one is uploaded like any other."""
    doc = _checkout(tmp_path / "repo", form)
    body = _request(form, library="some_lib", pin_order_files=["nowhere.spice"])
    doc.write_text(json.dumps(body))
    local_rc, local = _run(capsys, _argv(doc))

    rc, report = _run(capsys, _batch(doc))

    assert (local_rc, rc) == (0, 0), report
    assert _matches_local(report, local)
    sent = fake.runner_requests[-1]["reference"]
    assert not {"library", "pin_order_files"} & set(sent)
    assert "pdk_variant" not in fake.job_json


# --------------------------------------------------------------------------- #
# A report that is not this request's is never a verdict
# --------------------------------------------------------------------------- #


def _set_digest(report: dict) -> None:
    report["environment"]["reference_sha256"] = "0" * 64


def _add_include(report: dict) -> None:
    report["environment"]["reference_netlist_closure"].append({"sha256": "0" * 64})


def _drop_closure(report: dict) -> None:
    del report["environment"]["reference_netlist_closure"]


def _change_map(report: dict) -> None:
    report["reference_conversion"]["device_map"] = {"my_fuse": "nfet"}


def _drop_conversion(report: dict) -> None:
    del report["reference_conversion"]


def _invent_conversion(report: dict) -> None:
    report["reference_conversion"] = {"form": "subckt-call"}


@pytest.mark.parametrize(
    ("form", "edit", "named"),
    [
        ("plain-element", _set_digest, "environment.reference_sha256"),
        ("subckt-call", _set_digest, "environment.reference_sha256"),
        ("omitted", _add_include, "environment.reference_netlist_closure"),
        ("omitted", _drop_closure, "environment.reference_netlist_closure"),
        ("plain-element", _drop_closure, "environment.reference_netlist_closure"),
        ("subckt-call", _drop_closure, "environment.reference_netlist_closure"),
        ("subckt-call", _change_map, "reference_conversion.device_map"),
        ("subckt-call", _drop_conversion, "reference_conversion.form"),
        ("omitted", _invent_conversion, "reference_conversion.form"),
    ],
)
def test_altered_report_is_refused_without_a_verdict(
    tmp_path, fake, capsys, form, edit, named
) -> None:
    repo = tmp_path / "repo"
    doc = _checkout(repo, form)
    out = repo / "lvs-report.json"
    _tamper(fake, edit)

    rc, error = _run(capsys, _batch(doc, "-o", str(out)))

    assert rc == 1, error
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE
    assert any(p.startswith(named) for p in error["error"]["input_mismatches"])
    assert not out.exists()


@pytest.mark.parametrize(
    ("submitted", "attached"),
    [
        (_request("subckt-call"), _request("plain-element")),
        (
            _request("subckt-call"),
            _request("subckt-call", device_map={"my_fuse": "nfet"}),
        ),
        (_request("subckt-call"), _request("subckt-call", deck="sky130")),
        (_request("omitted"), _request("subckt-call")),
    ],
)
def test_attach_with_another_conversion_request_is_refused(
    tmp_path, fake, capsys, submitted, attached
) -> None:
    doc = _checkout(tmp_path / "repo", "subckt-call")
    doc.write_text(json.dumps(submitted))
    rc, _ = _run(capsys, _batch(doc, "--submit-only"))
    assert rc == 0
    doc.write_text(json.dumps(attached))

    rc, error = _run(capsys, _batch(doc, "--attach", _launched_id(fake)))

    assert rc == 1, error
    assert error["error"]["code"] == "attach_request_mismatch"


# --------------------------------------------------------------------------- #
# The supported boundary: one self-contained netlist
# --------------------------------------------------------------------------- #

_INCLUDES = (
    ".include cells.spice",
    ".INC 'cells.spice'",
    '.include"cells.spice"',
    "  .include\n+ cells.spice",
    ".lib cells.spice tt",
    ".lib 'cells.spice'\n+ tt",
)


@pytest.mark.parametrize("dependency", ["tracked", "untracked", "excluded"])
@pytest.mark.parametrize("form", FORMS)
def test_netlist_with_an_include_is_refused_before_upload(
    tmp_path, fake, capsys, form, dependency
) -> None:
    repo = tmp_path / "repo"
    doc = _checkout(repo, form, netlist=".include cells.spice\n" + _netlist(form))
    (repo / "cells.spice").write_text(".SUBCKT unused a\n.ENDS\n")
    if dependency != "untracked":
        _commit(repo, "cells", "cells.spice")
    extra = ("--batch-exclude", "cells.spice") if dependency == "excluded" else ()

    rc, error = _run(capsys, _batch(doc, *extra))

    assert rc == 1, error
    message = error["error"]["message"]
    assert "self-contained SPICE reference.netlist" in message
    assert ".include cells.spice" in message
    assert fake.calls == []


@pytest.mark.parametrize("directive", _INCLUDES)
def test_every_spelling_the_reader_follows_is_found(tmp_path, directive) -> None:
    path = tmp_path / "ref.spice"
    path.write_text(f"* title\n{directive}\n" + _netlist("plain-element"))
    assert len(file_directives(str(path))) == 1
    path.write_bytes(gzip.compress(path.read_bytes()))
    assert len(file_directives(str(path))) == 1


@pytest.mark.parametrize(
    "line",
    [
        "* .include cells.spice",
        ".lib tt",
        '.lib "typical"',
        ".lib 'typical'",
        ".lib tt.1v8",
        ".endl tt",
        "R1 a b 1 ; .inc x",
    ],
)
def test_lines_that_read_no_file_are_not_refused(tmp_path, line) -> None:
    path = tmp_path / "ref.spice"
    path.write_text(f"{line}\n")
    assert file_directives(str(path)) == []


@pytest.mark.parametrize(
    ("directive", "opens_a_file"),
    [
        (".lib typical", False),
        ('.lib "typical"', False),
        (".lib 'typical'", False),
        ('.lib "cells.spice"', False),
        (".lib tt.1v8", False),
        (".lib tt+25_c,a:b/d$e#f[0]", False),
        (".lib cells.spice", False),
        (".lib cells.spice tt", True),
        ('.lib "cells.spice" tt', True),
        (".lib 'cells.spice' 'tt'", True),
    ],
)
def test_lib_argument_count_matches_what_the_reader_opens(
    tmp_path, directive, opens_a_file
) -> None:
    """One argument, quoted or not, opens a section; two name a file."""
    (tmp_path / "cells.spice").write_text(".lib tt\n.SUBCKT fromlib a\n.ENDS\n.endl\n")
    path = tmp_path / "ref.spice"
    section = "" if opens_a_file else "R9 a b 1\n.endl\n"
    path.write_text(f"* title\n{directive}\n{section}" + _netlist("plain-element"))
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())

    circuits = {circuit.name for circuit in netlist.each_circuit()}

    assert ("FROMLIB" in circuits) is opens_a_file
    assert "TOP" in circuits
    assert bool(file_directives(str(path))) is opens_a_file


@pytest.mark.parametrize("section", ['"typical"', "tt.1v8"])
def test_library_section_submits_and_matches(tmp_path, fake, capsys, section) -> None:
    netlist = f".lib {section}\nR9 a b 1\n.endl\n" + _netlist("plain-element")
    doc = _checkout(tmp_path / "repo", "plain-element", netlist=netlist)
    local_rc, local = _run(capsys, _argv(doc))

    rc, report = _run(capsys, _batch(doc))

    assert (local_rc, rc) == (0, 0), report
    assert _matches_local(report, local)


def test_untracked_reference_refused(tmp_path, fake, capsys) -> None:
    repo = tmp_path / "repo"
    doc = _checkout(repo, "omitted")
    (repo / "other.spice").write_text(_netlist("omitted"))
    doc.write_text(json.dumps(_request("omitted", netlist="other.spice")))

    rc, error = _run(capsys, _batch(doc))

    assert rc == 1
    assert "not tracked by git" in error["error"]["message"]
    assert fake.calls == []


def test_upload_carries_the_original_netlist_bytes(tmp_path, fake, capsys) -> None:
    """The conversion happens on the runner: what travels is the source."""
    repo = tmp_path / "repo"
    doc = _checkout(repo, "subckt-call")
    rc, _ = _run(capsys, _batch(doc))
    assert rc == 0
    with tarfile.open(fake.uploads[lb.BATCH_TREE_FILENAME]) as archive:
        member = archive.extractfile("ref.spice")
        assert member is not None
        assert member.read() == (repo / "ref.spice").read_bytes()
    assert fake.runner_requests[-1]["reference"]["form"] == "subckt-call"

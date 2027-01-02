"""The layout-side extraction checkpoint of ``klt lvs`` (issue #11647).

``options.keep_extracted: true`` writes the extracted netlist; now a sidecar
beside it names the layout, deck, request inputs and versions that produced
it, and ``options.resume_extract: true`` reads that netlist back instead of
extracting again -- the second run of a request whose first run's compare
outlived its job cap. The fixture is the three-pad gate-level checkout of
``tests/lvs_batch_support.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import extract_netlist_write, lvs
from klayout_tools.lvs import LvsError, run_lvs
from lvs_batch_support import build_repo


@pytest.fixture
def pads(tmp_path, monkeypatch):
    repo = build_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    return repo


def _request(**options: object) -> str:
    request = json.loads(Path("lvs-pads.json").read_text())
    request.setdefault("options", {}).update(options)
    return json.dumps(request)


def _run(**options: object) -> dict:
    return run_lvs(_request(**options), progress=True)


def _netlist(repo: Path) -> Path:
    return repo / ".klt" / "lvs" / "top.spice"


def _sidecar(repo: Path) -> Path:
    return Path(str(_netlist(repo)) + ".checkpoint.json")


def test_keep_extracted_writes_the_checkpoint_beside_the_netlist(pads):
    report = _run(keep_extracted=True)

    assert report["status"] == "match"
    assert _netlist(pads).is_file()
    record = json.loads(_sidecar(pads).read_text())
    assert record["kind"] == "klt.lvs.layout-checkpoint/1"
    assert record["top"] == "top"
    assert record["netlist"] == "top.spice"
    assert (
        record["netlist_sha256"]
        == hashlib.sha256(_netlist(pads).read_bytes()).hexdigest()
    )
    assert record["layout"]["path"] == str(pads / "layout" / "pads.gds")
    assert record["layout"]["sha256"] == report["environment"]["layout_sha256"]
    assert record["deck"] == {
        "name": "sky130",
        "content_hash": report["provenance"]["deck"]["content_hash"],
    }
    assert record["extraction"]["abstract_cells"] == ["mylib__pad*"]
    assert record["extraction"]["top"] == "top"
    assert record["extraction"]["apply_resistor_fixed_offset"] is True
    assert [cell["cell"] for cell in record["state"]["abstracted_cells"]] == [
        entry["cell"] for entry in report["abstracted_cells"]
    ]
    assert record["klayout_version"] == report["provenance"]["klayout_version"]
    # The block is a resume's disclosure: a run that did not ask is unchanged.
    assert "layout_checkpoint" not in report


def test_resume_compares_the_retained_netlist_without_extracting(
    pads, capsys, monkeypatch
):
    first = _run(keep_extracted=True)
    capsys.readouterr()

    def no_extraction(*args, **kwargs):
        raise AssertionError("the layout was extracted again")

    monkeypatch.setattr(lvs, "extract_netlist_from_layout", no_extraction)
    resumed = _run(resume_extract=True)
    lines = capsys.readouterr().err.splitlines()

    assert resumed["status"] == "match"
    assert resumed["layout_checkpoint"] == {
        "requested": True,
        "resumed": True,
        "path": str(_netlist(pads)),
        "written_by": {
            "klt_version": first["provenance"]["klt_version"],
            "klayout_version": first["provenance"]["klayout_version"],
        },
        "reason": None,
    }
    assert resumed["environment"]["extracted_netlist"] == str(_netlist(pads))
    assert f"klt lvs: extract_layout resumed from {_netlist(pads)}" in lines
    assert not any(line.startswith("klt extract:") for line in lines)
    # The verdict and the retained extraction's own disclosures are the
    # first run's; the warnings are the pre-extracted shape's (a read-back
    # netlist registers only the device classes it instantiates, so the
    # classes-extracted-none advisories do not arise).
    for field in ("status", "counts", "abstracted_cells"):
        assert resumed[field] == first[field], field
    assert [m for m in resumed["mismatches"] if m["severity"] == "error"] == [
        m for m in first["mismatches"] if m["severity"] == "error"
    ]
    pre_extracted = json.loads(_request())
    pre_extracted["layout"] = {
        "netlist": str(_netlist(pads)),
        "top": "top",
        "deck": "sky130",
    }
    pre_extracted_report = run_lvs(json.dumps(pre_extracted))
    assert resumed["mismatches"] == pre_extracted_report["mismatches"]
    # A read-back netlist spells circuit names as SPICE does: upper case.
    assert resumed["top"] == pre_extracted_report["top"] == "TOP"
    assert resumed["provenance"]["input"] == first["provenance"]["input"]
    # The layout is still what the report pins, and no extraction ran: the
    # read-back is not an `extract_layout` stage of the timing.
    assert (
        resumed["environment"]["layout_sha256"] == first["environment"]["layout_sha256"]
    )
    assert "extract_layout" not in resumed["timing"]["stages"]
    assert "extract_layout" in first["timing"]["stages"]


def test_a_changed_layout_is_extracted_again_and_says_so(pads, capsys):
    first = _run(keep_extracted=True)
    capsys.readouterr()
    # What a changed layout looks like from the checkpoint's side: a record
    # of another digest than the file's.
    record = json.loads(_sidecar(pads).read_text())
    record["layout"]["sha256"] = "0" * 64
    _sidecar(pads).write_text(json.dumps(record))

    again = _run(resume_extract=True, keep_extracted=True)
    lines = capsys.readouterr().err.splitlines()

    assert again["status"] == "match"
    assert again["layout_checkpoint"]["resumed"] is False
    assert again["layout_checkpoint"]["path"] is None
    assert (
        "no extraction checkpoint of this layout is retained"
        in (again["layout_checkpoint"]["reason"])
    )
    assert any(
        line.startswith("klt lvs: extract_layout runs again: ") for line in lines
    )
    assert any(line.startswith("klt extract: extract_layout started") for line in lines)
    # The fresh run kept a checkpoint of its own, of the layout as it is.
    record = json.loads(_sidecar(pads).read_text())
    assert record["layout"]["sha256"] == again["environment"]["layout_sha256"]
    assert (
        again["environment"]["layout_sha256"] == first["environment"]["layout_sha256"]
    )


def test_replaced_layout_cannot_inherit_the_clean_contact_warnings(
    tmp_path, monkeypatch
):
    from klayout_tools import extract
    from test_lvs_abstract_contact_check import _array_gds, _lvs

    assert _lvs(tmp_path, "clean", abstract=True)["warnings"] == []
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["options"]["keep_extracted"] = True
    path.write_text(json.dumps(request))
    check = extract.parent_contact_warnings

    def replace_after_read(*args):
        _array_gds(tmp_path, "q_qb")
        return check(*args)

    with monkeypatch.context() as patched:
        patched.setattr(extract, "parent_contact_warnings", replace_after_read)
        with pytest.raises(LvsError, match="layout changed during extraction"):
            run_lvs(str(path))

    request["options"]["resume_extract"] = True
    path.write_text(json.dumps(request))
    fresh = run_lvs(str(path))
    assert fresh["layout_checkpoint"]["resumed"] is False
    (warning,) = fresh["warnings"]
    assert "BITCELL_0 " in warning
    resumed = run_lvs(str(path))
    assert resumed["layout_checkpoint"]["resumed"] is True
    assert resumed["warnings"] == fresh["warnings"]


def test_switching_a_symlink_only_during_the_native_read_cannot_poison_resume(
    tmp_path, monkeypatch
):
    from klayout_tools import extract
    from test_lvs_abstract_contact_check import _array_gds, _lvs

    expected = _lvs(tmp_path, "q_qb", abstract=True)["warnings"]
    assert len(expected) == 1 and "BITCELL_0 " in expected[0]
    link = tmp_path / "array.gds"
    fault = link.rename(tmp_path / "fault.gds")
    _array_gds(tmp_path, "clean")
    clean = link.rename(tmp_path / "clean.gds")
    link.symlink_to(fault)
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["options"]["keep_extracted"] = True
    path.write_text(json.dumps(request))
    preflight = extract.preflight_layout

    def switch_during_read(*args, **kwargs):
        link.unlink()
        link.symlink_to(clean)
        try:
            return preflight(*args, **kwargs)
        finally:
            link.unlink()
            link.symlink_to(fault)

    with monkeypatch.context() as patched:
        patched.setattr(extract, "preflight_layout", switch_during_read)
        saved = run_lvs(str(path))
    request["options"]["resume_extract"] = True
    path.write_text(json.dumps(request))
    resumed = run_lvs(str(path))
    assert resumed["layout_checkpoint"]["resumed"] is True
    assert resumed["warnings"] == saved["warnings"] == expected


def test_changing_only_layout_metadata_does_not_invalidate_the_read(pads, monkeypatch):
    source = pads / "layout" / "pads.gds"
    extract = lvs.extract_netlist_from_layout

    def change_metadata(*args, **kwargs):
        source.chmod(source.stat().st_mode ^ 0o100)
        return extract(*args, **kwargs)

    monkeypatch.setattr(lvs, "extract_netlist_from_layout", change_metadata)
    assert _run(keep_extracted=True)["status"] == "match"
    assert _run(resume_extract=True)["layout_checkpoint"]["resumed"]


@pytest.mark.parametrize("change", ["truncated", "edited", "legacy"])
def test_resume_requires_the_retained_netlists_exact_bytes(pads, change):
    _run(keep_extracted=True)
    path = _netlist(pads)
    if change == "legacy":
        record = json.loads(_sidecar(pads).read_text())
        del record["netlist_sha256"]
        _sidecar(pads).write_text(json.dumps(record))
    elif change == "truncated":
        path.write_bytes(b"")
    else:
        path.write_bytes(path.read_bytes() + b"* still valid SPICE, different bytes\n")

    report = _run(resume_extract=True, keep_extracted=True)
    assert report["status"] == "match"
    assert report["layout_checkpoint"]["resumed"] is False
    assert "netlist digest" in report["layout_checkpoint"]["reason"]
    assert _run(resume_extract=True)["layout_checkpoint"]["resumed"] is True


def test_resume_parses_the_verified_bytes_if_the_retained_file_is_replaced(
    pads, monkeypatch
):
    from klayout_tools import _c_stdout

    _run(keep_extracted=True)
    public_path = _netlist(pads)
    original = public_path.read_bytes()
    real_read = _c_stdout.read_netlist

    def replace_at_parse(netlist, path, reader):
        public_path.write_bytes(b"truncated")
        assert Path(path).read_bytes() == original
        return real_read(netlist, path, reader)

    from klayout_tools.lvs_checkpoint import read_checkpoint_netlist

    monkeypatch.setattr(_c_stdout, "read_netlist", replace_at_parse)
    netlist, error = read_checkpoint_netlist(
        str(public_path), "sky130", None, hashlib.sha256(original).hexdigest()
    )
    assert error is None
    assert netlist.top_circuit().name == "TOP"


def test_failed_rewrite_preserves_the_previous_checkpoint(pads, monkeypatch):
    _run(keep_extracted=True)

    def fail(netlist, path, writer, description):
        Path(path).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(extract_netlist_write, "write_spice_netlist", fail)
    with pytest.raises(LvsError, match="could not write extracted netlist"):
        _run(keep_extracted=True)
    assert _run(resume_extract=True)["layout_checkpoint"]["resumed"] is True


def test_a_checkpoint_of_other_extraction_inputs_is_not_used(pads, capsys):
    _run(keep_extracted=True)
    capsys.readouterr()
    request = json.loads(_request(resume_extract=True))
    request["layout"]["top_cell_pins"] = True

    report = run_lvs(json.dumps(request), progress=True)
    lines = capsys.readouterr().err.splitlines()

    assert report["layout_checkpoint"]["resumed"] is False
    assert "extraction inputs differ" in report["layout_checkpoint"]["reason"]
    assert any("was not used" in line for line in lines)


def test_resume_needs_the_inline_extraction_shape(pads):
    with pytest.raises(LvsError, match="options.resume_extract must be true or false"):
        _run(resume_extract="yes")
    request = json.loads(Path("lvs-pads.json").read_text())
    request["layout"] = {"netlist": "kept.spice", "top": "pads"}
    request["options"] = {"resume_extract": True}
    Path("kept.spice").write_text(".subckt pads a b\nR1 a b 1k\n.ends\n")
    with pytest.raises(
        LvsError, match="options.resume_extract applies to inline extraction"
    ):
        run_lvs(json.dumps(request))


def test_a_missing_or_unreadable_checkpoint_is_found_as_none(tmp_path):
    from klayout_tools.lvs_checkpoint import KIND, find_checkpoint

    # No artifacts directory at all.
    assert find_checkpoint(str(tmp_path), top="top", layout_sha256="a" * 64) is None
    (tmp_path / ".klt" / "lvs").mkdir(parents=True)
    assert find_checkpoint(str(tmp_path), top="top", layout_sha256="a" * 64) is None
    # A sidecar of another kind, or not JSON, is passed over.
    (tmp_path / ".klt" / "lvs" / "top.spice.checkpoint.json").write_text("{")
    assert find_checkpoint(str(tmp_path), top="top", layout_sha256="a" * 64) is None
    (tmp_path / ".klt" / "lvs" / "top.spice.checkpoint.json").write_text(
        json.dumps({"kind": "something.else", "layout": {"sha256": "a" * 64}})
    )
    assert find_checkpoint(str(tmp_path), top="top", layout_sha256="a" * 64) is None
    # The right kind and digest, but the netlist beside it is gone.
    (tmp_path / ".klt" / "lvs" / "top.spice.checkpoint.json").write_text(
        json.dumps({"kind": KIND, "layout": {"sha256": "a" * 64}})
    )
    assert find_checkpoint(str(tmp_path), top=None, layout_sha256="a" * 64) is None
    (tmp_path / ".klt" / "lvs" / "top.spice").write_text(".end\n")
    found = find_checkpoint(str(tmp_path), top=None, layout_sha256="a" * 64)
    assert found is not None and found.path.endswith("top.spice")
    # With a top named, only that top's netlist is looked at.
    (tmp_path / ".klt" / "lvs" / "other.spice").write_text(".end\n")
    (tmp_path / ".klt" / "lvs" / "other.spice.checkpoint.json").write_text(
        json.dumps({"kind": KIND, "layout": {"sha256": "b" * 64}})
    )
    assert find_checkpoint(str(tmp_path), top="top", layout_sha256="b" * 64) is None


def test_a_checkpoint_is_refused_for_any_changed_input():
    from klayout_tools.lvs_checkpoint import refusal

    record = {
        "deck": {"name": "sky130", "content_hash": "sha256:1"},
        "extraction": {"top": "top"},
        "klayout_version": "0.30.14",
    }
    same = dict(
        deck="sky130",
        deck_hash="sha256:1",
        extraction={"top": "top"},
        klayout_version="0.30.14",
    )

    assert refusal(record, **same) is None
    assert "extracted with deck 'sky130', not 'gf180mcu'" in refusal(
        record, **{**same, "deck": "gf180mcu"}
    )
    assert "deck has changed" in refusal(record, **{**same, "deck_hash": "sha256:2"})
    assert "extraction inputs differ" in refusal(
        record, **{**same, "extraction": {"top": "TOP"}}
    )
    assert "KLayout is 0.30.15 now" in refusal(
        record, **{**same, "klayout_version": "0.30.15"}
    )
    # A deck with no resolvable hash is not held against the record.
    assert refusal(record, **{**same, "deck_hash": None}) is None


def test_an_unreadable_retained_netlist_is_an_error_not_a_verdict(tmp_path):
    from klayout_tools.lvs_checkpoint import read_checkpoint_netlist

    netlist, error = read_checkpoint_netlist(
        str(tmp_path / "gone.spice"), "sky130", None, "0" * 64
    )
    assert netlist is None and "could not read" in error
    broken = tmp_path / "broken.spice"
    broken.write_text(".subckt top a b\nR1 a\n.ends\n")
    netlist, error = read_checkpoint_netlist(
        str(broken), "sky130", None, hashlib.sha256(broken.read_bytes()).hexdigest()
    )
    assert netlist is None and error is not None


def test_a_checkpoint_that_cannot_be_written_is_a_clean_error(tmp_path):
    from klayout_tools.lvs_checkpoint import write_checkpoint

    with pytest.raises(LvsError, match="could not write the extraction checkpoint"):
        write_checkpoint(
            str(tmp_path / "top.spice"),
            top="top",
            layout_path="x.gds",
            layout_sha256="a" * 64,
            deck="sky130",
            deck_hash=None,
            extraction={},
            state={"abstracted_cells": [object()]},
        )


def test_resume_is_refused_for_another_engine(pads):
    request = json.loads(_request(resume_extract=True))
    request["engine"] = "netgen"
    with pytest.raises(LvsError, match="only supported for engine 'klayout'"):
        run_lvs(json.dumps(request))


def _identity(**overrides: object) -> dict:
    from klayout_tools.lvs_checkpoint import extraction_identity
    from klayout_tools.lvs_pin_options import parse_layout_pin_options

    given: dict = dict(
        deck="sky130",
        deck_options=None,
        label_layers=None,
        abstraction=None,
        def_net_names=False,
        def_pins=None,
        join_same_named_nets=False,
        top="top",
        pin_options=parse_layout_pin_options({}, engine="klayout"),
        ignore_devices_in_cells=(),
        apply_resistor_fixed_offset=True,
        engine="klayout",
        hierarchical=False,
    )
    given.update(overrides)
    return extraction_identity(**given)


def test_a_hierarchical_extraction_does_not_stand_for_a_flat_one():
    assert _identity() != _identity(hierarchical=True)


def test_an_edited_abstract_cell_lef_changes_the_identity(tmp_path):
    from klayout_tools.lvs_abstract_cells import _LayoutAbstraction

    lef = tmp_path / "cells.lef"
    abstraction = _LayoutAbstraction(("pad*",), (str(lef),), {}, {})
    # A missing LEF is extraction's error to report, not the identity's.
    missing = _identity(abstraction=abstraction)
    assert missing["abstract_cell_lef"] == [[str(lef), None]]
    lef.write_text("MACRO pad\nEND pad\n")
    before = _identity(abstraction=abstraction)
    assert _identity(abstraction=abstraction) == before
    lef.write_text("MACRO pad\n  PIN A\n  END A\nEND pad\n")
    assert _identity(abstraction=abstraction) != before


def test_lef_directory_read_error_is_an_lvs_error(tmp_path, monkeypatch):
    from klayout_tools.lvs_abstract_cells import _LayoutAbstraction

    def deny_listing(path):
        raise PermissionError(path)

    abstraction = _LayoutAbstraction(("pad*",), (str(tmp_path),), {}, {}, True)
    monkeypatch.setattr("os.listdir", deny_listing)
    with pytest.raises(LvsError, match="could not read layout.abstract_cell_lef"):
        _identity(abstraction=abstraction)

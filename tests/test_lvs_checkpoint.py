"""The layout-side extraction checkpoint of ``klt lvs`` (issue #11647).

``options.keep_extracted: true`` writes the extracted netlist; now a sidecar
beside it names the layout, deck, request inputs and versions that produced
it, and ``options.resume_extract: true`` reads that netlist back instead of
extracting again -- the second run of a request whose first run's compare
outlived its job cap. The fixture is the three-pad gate-level checkout of
``tests/lvs_batch_support.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import lvs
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

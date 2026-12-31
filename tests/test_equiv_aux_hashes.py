"""Per-file auxiliary input evidence, ``provenance.input.aux_hashes`` (issue
#12330): which liberty, blackbox file or FSM map a report pinned, per side,
beside the aggregate ``aux_content_hash``.

The stubbed engine pins the block both engines report. Live Yosys covers the
FSM map, which only a real sequential run reads all the way to a verdict.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest

from helpers.equiv_pdk_fixtures import (
    GATE_CELLS,
    GOLD_CELLS,
    LIB,
    SCRIPT_BY_ENGINE,
    commit,
    install_fake_yosys,
    install_pdk,
    liberty,
    pdk_liberty,
    write_local_liberty,
    write_request,
)
from klayout_tools import equiv_aux
from klayout_tools._digest import sha256_file
from klayout_tools._provenance import combined_content_hash
from klayout_tools.equiv import check_equiv_report, rerun_equiv_report, run_equiv
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_snapshot import PinnedReads
from test_equiv_fsm_encoding import (
    _COUNTER_MAP,
    _COUNTER_RTL,
    _RING_RTL,
    _SWAPPED_MAP,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

AGGREGATE_FIELD = "provenance.input.aux_content_hash"
FIELD = "provenance.input.aux_hashes"


def _entry(role: str, path: str | Path) -> dict:
    return {"role": role, "path": str(path), "sha256": sha256_file(str(path))}


def _without_field(report: dict) -> dict:
    legacy = copy.deepcopy(report)
    del legacy["provenance"]["input"]["aux_hashes"]
    return legacy


# --------------------------------------------------------------------------- #
# The block's shape
# --------------------------------------------------------------------------- #


def test_every_occurrence_is_recorded_with_its_side_role_and_original_path(tmp_path):
    """Every side field, each file of a list, one file named twice, and a
    symlink: entries name the request's resolved paths, never the private
    copies the digests were read from."""
    names = ("top.v", "a.lib", "f.lib", "m1.v", "m2.v", "m.lib")
    for name in names:
        (tmp_path / name).write_text(f"// {name}\n", encoding="utf-8")
    top, a_lib, f_lib, m1, m2, m_lib = (str(tmp_path / name) for name in names)
    link = tmp_path / "link.lib"
    link.symlink_to("a.lib")
    gold = {"sources": [top], "liberty": str(link), "liberty_fallback": f_lib}
    gate = {
        "sources": [top],
        "liberty": a_lib,
        "blackbox_verilog": [m2, m1],
        "blackbox_liberty": [m_lib],
    }

    inputs = equiv_aux.ProofInputs.capture(gold, gate, scratch_dir=str(tmp_path))
    block = inputs.verified_hashes()

    assert block["aux_hashes"] == {
        "gold": [_entry("liberty", link), _entry("liberty_fallback", f_lib)],
        "gate": [
            _entry("liberty", a_lib),
            _entry("blackbox_verilog", m2),
            _entry("blackbox_verilog", m1),
            _entry("blackbox_liberty", m_lib),
        ],
        "request": [],
    }
    assert block["aux_content_hash"] == combined_content_hash(
        [str(link), f_lib, a_lib, m2, m1, m_lib]
    )


@pytest.mark.parametrize("engine", sorted(SCRIPT_BY_ENGINE))
def test_a_file_that_cannot_be_opened_ends_the_run_without_a_report(
    tmp_path, monkeypatch, engine
):
    install_fake_yosys(monkeypatch)
    local = write_local_liberty(tmp_path)
    request = write_request(tmp_path, engine=engine, gate_liberty=local)
    real_open = PinnedReads.open

    def denied(self, path):
        if path == local:
            raise PermissionError(13, "Permission denied", path)
        return real_open(self, path)

    monkeypatch.setattr(PinnedReads, "open", denied)

    with pytest.raises(EquivError, match="could not copy equivalence inputs"):
        run_equiv(request)


@pytest.mark.parametrize("engine", sorted(SCRIPT_BY_ENGINE))
def test_both_engines_record_a_selected_and_an_explicit_liberty(
    tmp_path, monkeypatch, engine
):
    install_fake_yosys(monkeypatch)
    selected = pdk_liberty(install_pdk(monkeypatch, tmp_path))
    local = write_local_liberty(tmp_path)
    options = {"gold": GOLD_CELLS, "gate": GATE_CELLS, "engine": engine}

    both = run_equiv(write_request(tmp_path, pdk={"cell_library": LIB}, **options))
    one = run_equiv(
        write_request(
            tmp_path, pdk={"cell_library": LIB}, gate_liberty=local, **options
        )
    )

    assert both["provenance"]["input"]["aux_hashes"] == {
        "gold": [_entry("liberty", selected)],
        "gate": [_entry("liberty", selected)],
        "request": [],
    }
    assert one["provenance"]["input"]["aux_hashes"] == {
        "gold": [_entry("liberty", selected)],
        "gate": [_entry("liberty", local)],
        "request": [],
    }


@pytest.mark.parametrize("engine", sorted(SCRIPT_BY_ENGINE))
def test_a_request_without_aux_inputs_records_no_entries(tmp_path, monkeypatch, engine):
    install_fake_yosys(monkeypatch)

    report = run_equiv(write_request(tmp_path, engine=engine))

    assert "aux_hashes" not in report["provenance"]["input"]
    assert "aux_content_hash" not in report["provenance"]["input"]


# --------------------------------------------------------------------------- #
# --check / --rerun
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("engine", sorted(SCRIPT_BY_ENGINE))
def test_a_report_predating_the_field_still_checks_and_reruns_as_a_match(
    tmp_path, monkeypatch, engine
):
    install_fake_yosys(monkeypatch)
    local = write_local_liberty(tmp_path)
    request = write_request(tmp_path, engine=engine, gate_liberty=local)
    report = run_equiv(request)
    committed = commit(tmp_path, _without_field(report))

    cheap = check_equiv_report(committed, request)
    full = rerun_equiv_report(committed, request)

    assert cheap["status"] == "match"
    assert cheap == check_equiv_report(commit(tmp_path, report), request) | {
        "report": cheap["report"]
    }
    assert (full["status"], full["drift"]) == ("match", [])


def test_cheap_check_reads_no_file_after_one_that_is_gone(tmp_path, monkeypatch):
    install_fake_yosys(monkeypatch)
    gold_lib = write_local_liberty(tmp_path)
    gate_lib = tmp_path / "gate.lib"
    gate_lib.write_text(liberty("gate"), encoding="utf-8")
    request = write_request(tmp_path, gold_liberty=gold_lib, gate_liberty=str(gate_lib))
    committed = commit(tmp_path, run_equiv(request))

    def read(path):
        if path == gold_lib:
            return None  # gone since the request was resolved
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(equiv_aux, "sha256_file", read)
    result = check_equiv_report(committed, request)

    assert result["status"] == "drifted"
    entry = next(c for c in result["checks"] if c["field"] == AGGREGATE_FIELD)
    assert (entry["actual"], entry["match"]) == (None, False)


def test_rerun_locates_a_changed_file(tmp_path, monkeypatch):
    install_fake_yosys(monkeypatch)
    local = write_local_liberty(tmp_path)
    request = write_request(tmp_path, gate_liberty=local)
    committed = commit(tmp_path, run_equiv(request))
    Path(local).write_text(liberty("local") + "/* edited */\n", encoding="utf-8")

    result = rerun_equiv_report(committed, request)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        AGGREGATE_FIELD,
        f"{FIELD}.gate.0.sha256",
    ]


# --------------------------------------------------------------------------- #
# Live Yosys: a gate Liberty beside the request's FSM map
# --------------------------------------------------------------------------- #


def _fsm_request(tmp_path: Path, engine: str = "yosys-sequential") -> str:
    (tmp_path / "map.enc").write_text(_COUNTER_MAP, encoding="utf-8")
    return write_request(
        tmp_path,
        gold=_COUNTER_RTL,
        gate=_RING_RTL,
        engine=engine,
        gate_liberty=write_local_liberty(tmp_path),
    )


def _add_map(request: str) -> str:
    path = Path(request)
    text = path.read_text(encoding="utf-8")
    path.write_text(f'{{"fsm_encoding": "map.enc", {text[1:]}', encoding="utf-8")
    return request


@needs_yosys
@pytest.mark.parametrize(
    ("name", "edited", "moved"),
    [
        ("map.enc", _SWAPPED_MAP, ("request", "fsm_encoding")),
        ("local.lib", liberty("local") + "/* edited */\n", ("gate", "liberty")),
    ],
    ids=["map-only", "liberty-only"],
)
def test_one_edited_file_moves_its_entry_and_the_aggregate_alone(
    tmp_path, name, edited, moved
):
    request = _add_map(_fsm_request(tmp_path))
    report = run_equiv(request)
    before = report["provenance"]["input"]
    assert before["aux_hashes"] == {
        "gold": [],
        "gate": [_entry("liberty", tmp_path / "local.lib")],
        "request": [_entry("fsm_encoding", tmp_path / "map.enc")],
    }

    (tmp_path / name).write_text(edited, encoding="utf-8")
    result = rerun_equiv_report(commit(tmp_path, report), request)
    after = result["fresh"]["provenance"]["input"]

    side, role = moved
    other = "gate" if side == "request" else "request"
    assert after["aux_hashes"][side] == [_entry(role, tmp_path / name)]
    assert after["aux_hashes"][side] != before["aux_hashes"][side]
    assert after["aux_hashes"][other] == before["aux_hashes"][other]
    assert after["source_hashes"] == before["source_hashes"]
    assert after["content_hash"] == before["content_hash"]
    assert after["aux_content_hash"] != before["aux_content_hash"]
    located = [e["field"] for e in result["drift"] if e["field"].startswith(FIELD)]
    assert located == [f"{FIELD}.{side}.0.sha256"]


@needs_yosys
def test_the_combinational_engine_records_no_map_it_does_not_read(tmp_path):
    (tmp_path / "map.enc").write_text(_COUNTER_MAP, encoding="utf-8")
    local = write_local_liberty(tmp_path)
    request = _add_map(write_request(tmp_path, gate_liberty=local))

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["provenance"]["input"]["aux_hashes"] == {
        "gold": [],
        "gate": [_entry("liberty", local)],
        "request": [],
    }

"""Guards around filesource staging (#11656): card forms, runner-resident
records, cap accounting, klt's own output names and the runner feature.

The card forms were each measured to load the record on ngspice 47.
"""

from __future__ import annotations

import hashlib

import pytest

from helpers.sim_filesource import DATA, _deck, _write
from klayout_tools import sim_checkpoint
from klayout_tools import sim_staging as st
from klayout_tools import sim_staging_data as sd
from klayout_tools.sim_batch_contract_preflight import runner_preflight_script
from klayout_tools.sim_batch_contract_spec import (
    _MANDATORY_RUNNER_FEATURES,
    _request_features,
)
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_provenance import closure_entries

PARAMS = "amploffset=[0] amplscale=[1])\n"


def _stage(netlist, **kwargs):
    return st.stage_netlist(str(netlist), netlist_staged_name="netlist.cir", **kwargs)


@pytest.mark.parametrize(
    "card",
    [
        '.model fs filesource (FILE="rec/a.dat" ',
        '.model fs filesource (\n* comment\n\n$ more\n// and\n+ File="rec/a.dat" ',
        '.model fs\n+ filesource (file="rec/a.dat" ',
        '.model\n* comment\n+ fs filesource (file="rec/a.dat" ',
        '.model fs filesource (file=\n+ "rec/a.dat" ',
        '.model fs filesource (file\r\n+ ="rec/a.dat" ',
    ],
    ids=["upper", "comment-gap", "type", "name", "split-value", "split-equals"],
)
def test_logical_card_forms_deliver_and_hash_the_record(tmp_path, card):
    record = _write(tmp_path, "rec/a.dat", DATA)
    netlist = _write(tmp_path, "tb.cir", f"* tb\n{card}{PARAMS}r1 n 0 1k\n")

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.files] == ["netlist.cir", "a.dat"]
    assert '"a.dat"' in staged.netlist.content
    assert "rec/a.dat" not in staged.netlist.content
    digest = closure_entries(staged, str(tmp_path))[1]["sha256"]
    assert digest == hashlib.sha256(record.read_bytes()).hexdigest()


def test_a_card_ends_at_the_next_line_that_is_not_a_continuation(tmp_path):
    netlist = _write(
        tmp_path,
        "tb.cir",
        '* tb\n.model fs d\nr1 n 0 1k\n+ filesource (file="nope.dat")\n',
    )

    assert _stage(netlist).includes == ()


def test_a_comment_naming_filesource_is_no_card(tmp_path):
    assert sd.data_file_refs(["* filesource\n"]) == []


def _resident(tmp_path):
    root = tmp_path / "pdk"
    record = _write(tmp_path, "pdk/rec.dat", DATA)
    netlist = _write(
        tmp_path, "tb.cir", f'* tb\n.model fs filesource (file="{record}" {PARAMS}'
    )
    return str(root), record, netlist


def test_local_resume_key_hashes_a_runner_resident_record(tmp_path):
    root, record, netlist = _resident(tmp_path)

    def key():
        return sim_checkpoint.netlist_closure_key(
            {"engine": "ngspice", "models": {"pdk": "sky130A", "pdk_root": root}},
            str(netlist),
            local=True,
        )

    before = key()
    record.write_text(DATA.replace("20e-6 1", "20e-6 2"))

    assert before == [{"sha256": hashlib.sha256(DATA.encode()).hexdigest()}]
    assert key() == [{"sha256": hashlib.sha256(record.read_bytes()).hexdigest()}]


def test_off_host_runner_resident_record_is_never_reused(tmp_path, monkeypatch):
    """The submitter cannot vouch for the runner's bytes: a fresh nonce."""
    root, record, netlist = _resident(tmp_path)
    monkeypatch.setattr(st, "host_resolved_roots", lambda request: (root,))

    first = sim_checkpoint.netlist_closure_key({}, str(netlist))
    staged = _stage(netlist, roots=(root,))

    assert first[0]["host_resolved"] == str(record)
    assert (
        first[0]["nonce"]
        != sim_checkpoint.netlist_closure_key({}, str(netlist))[0]["nonce"]
    )
    assert closure_entries(staged, str(tmp_path))[1] == {
        "target": str(record),
        "sha256": None,
        "unhashed_reason": "pdk_root",
    }
    assert sd.mark_data_files({}, str(netlist), "batch") == {}


@pytest.mark.parametrize("cap", ["files", "bytes"])
def test_a_second_reference_to_one_record_is_not_counted_again(
    tmp_path, monkeypatch, cap
):
    if cap == "files":
        monkeypatch.setattr(st, "MAX_STAGED_INCLUDES", 2)
    else:
        monkeypatch.setattr(sd, "MAX_STAGED_DATA_BYTES", len(DATA))
    _write(tmp_path, "a.dat", DATA)
    card = f'.model {{}} filesource (file="a.dat" {PARAMS}'
    netlist = _write(tmp_path, "tb.cir", "* tb\n" + card.format("x") + card.format("y"))

    assert [item.staged_name for item in _stage(netlist).includes] == ["a.dat"]


@pytest.mark.parametrize("name", ["corner.cir", "NGSPICE.log", "w.raw", ".spiceinit"])
def test_an_output_name_is_refused_and_the_record_is_untouched(tmp_path, name):
    netlist = _deck(tmp_path, f'"{name}"')
    record = _write(tmp_path, name, DATA)

    with pytest.raises(st.IncludeStagingError, match="reserves for its own"):
        _stage(netlist)
    with pytest.raises(SimError, match="reserves for its own"):
        sd.link_data_files(str(netlist), str(tmp_path / "corner"))

    assert record.read_text() == DATA
    assert not (tmp_path / "corner" / name).is_symlink()


@pytest.mark.parametrize(
    ("target", "message"),
    [("/no/such/tb.dat", "not found"), ("$DATA/tb.dat", "names a `\\$VAR`")],
)
def test_executing_host_refuses_before_launch(tmp_path, target, message):
    netlist = _deck(tmp_path, f'"{target}"')

    with pytest.raises(SimError, match=message):
        sd.link_data_files(str(netlist), str(tmp_path / "corner"))


@pytest.mark.parametrize("absolute", [False, True])
def test_a_job_shipping_data_requires_the_runner_feature(tmp_path, absolute):
    netlist = _deck(tmp_path)
    if absolute:
        netlist = _deck(tmp_path, f'"{tmp_path / "noise.dat"}"')

    marked = sd.mark_data_files({}, str(netlist), "remote")

    assert marked == {sd.STAGED_DATA_FILES_FIELD: True}
    assert _request_features(marked) == ["filesource_data"]
    assert "filesource_data" in _MANDATORY_RUNNER_FEATURES
    script = runner_preflight_script(
        "0.10.15.dev1",
        enforce=False,
        required_features=tuple(_request_features(marked)),
    )
    assert "KLT_DATA_REPLAY" in script
    assert sd.mark_data_files({}, str(netlist), "local") == {}


def test_a_job_without_data_is_not_marked(tmp_path):
    netlist = _write(tmp_path, "tb.cir", "* tb\nr1 n 0 1k\n")

    assert sd.mark_data_files({}, str(netlist), "batch") == {}

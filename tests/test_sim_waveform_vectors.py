"""Tests for `klt sim`'s `options.waveform_vectors` (issue #8317).

The option selects what the ngspice `write` puts in `waveform.raw` -- and so
the `waveform.raw.json` artifact and the `waveform_max_bytes` verdict --
without touching the resident set measurements read. `subprocess.run` is
stubbed (no ngspice needed); the real-engine cases live in
`test_sim_waveform_vectors_live.py`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_echo_checks,
    sim_remote,
    sim_waveform_artifact,
    sim_waveform_opts,
)
from test_sim_save_mode import _capture_decks, _write_body, _write_deck, _write_request

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_CARD = {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=1u"}
_POINT = sim.CornerPoint("tt", {"vdd": 1.8}, 27)


def _validate(options, want_waveforms=True, engine="ngspice"):
    return sim_waveform_opts.validate_vectors(
        options, want_waveforms=want_waveforms, engine=engine
    )


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


def test_validate_absent_is_empty():
    assert _validate({}) == ()
    assert _validate({}, want_waveforms=False, engine="xyce") == ()


def test_validate_normalizes_and_dedups():
    opts = {"waveform_vectors": ["V(Out)", "v(out)", " i(vdd) "]}
    assert _validate(opts) == ("v(out)", "i(vdd)")


@pytest.mark.parametrize(
    "value", [None, [], "v(out)", [""], ["v(out) v(in)"], [1], {"a": 1}]
)
def test_validate_rejects_malformed(value):
    with pytest.raises(sim.SimError, match="options.waveform_vectors"):
        _validate({"waveform_vectors": value})


def test_validate_requires_waveforms():
    with pytest.raises(sim.SimError, match="requires options.waveforms"):
        _validate({"waveform_vectors": ["v(out)"]}, want_waveforms=False)


def test_validate_refuses_xyce():
    with pytest.raises(sim.SimError, match='engine "xyce"'):
        _validate({"waveform_vectors": ["v(out)"]}, engine="xyce")


@pytest.mark.parametrize("save_mode", ["all", "netlist"])
def test_run_sim_accepts_every_save_mode(tmp_path, monkeypatch, save_mode):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [_CARD],
            "options": {
                "waveforms": True,
                "save_mode": save_mode,
                "waveform_vectors": ["v(out)"],
            },
        },
    )
    decks = _capture_decks(monkeypatch)
    sim.run_sim(str(request))
    (deck,) = decks
    write = next(line for line in deck.splitlines() if line.startswith("write "))
    assert write.endswith("waveform.raw v(out)")
    assert ("save all" in deck.splitlines()) is (save_mode == "all")


def test_run_sim_without_waveforms_is_refused(tmp_path, monkeypatch):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [_CARD],
            "options": {"waveform_vectors": ["v(out)"]},
        },
    )
    decks = _capture_decks(monkeypatch)
    with pytest.raises(sim.SimError, match="requires options.waveforms"):
        sim.run_sim(str(request))
    assert decks == []


# --------------------------------------------------------------------------- #
# Deck generation
# --------------------------------------------------------------------------- #


def test_write_selects_vectors_and_keeps_saved_set(tmp_path):
    raw = str(tmp_path / "w.raw")
    lines = _write_deck(
        tmp_path,
        _POINT,
        measurements_spec=[_CARD],
        raw_path=raw,
        save_vectors=("v(in)",),
        waveform_vectors=("v(out)", "i(vdd)"),
    )
    assert f"write {raw} v(out) i(vdd)" in lines
    # The resident set is still save_vectors plus what measurements need.
    assert lines[lines.index(".control") + 1] == "save v(in) v(out)"


def test_absent_option_deck_is_unchanged(tmp_path):
    kwargs = {"measurements_spec": [_CARD], "raw_path": str(tmp_path / "w.raw")}
    plain = _write_deck(tmp_path, _POINT, **kwargs)
    assert plain == _write_deck(tmp_path, _POINT, waveform_vectors=(), **kwargs)
    assert f"write {tmp_path / 'w.raw'}" in plain


#: How `waveform.raw.json` names a device current saved by `.save @dev[id]`:
#: the spelling a caller copies from an unfiltered waveform (issue #10026).
_DEVICE_CURRENT = "i(@m.xdut.m1[id])"

_RAW_DEVICE = """Title: t
Date: x
Plotname: Transient Analysis
Flags: real
No. Variables: 3
No. Points: 2
Variables:
\t0\ttime\ttime
\t1\tv(out)\tvoltage
\t2\ti(@m.xdut.m1[id])\tcurrent
Values:
  0\t0.0e+00
\t1.0e+00
\t-4.9e-05

  1\t1.0e-06
\t2.0e+00
\t-4.9e-05
"""


def test_write_unwraps_the_artifact_spelling_of_a_device_current(tmp_path):
    """ngspice's `write` takes the bare `@dev[param]`; passing the artifact's
    `i(@dev[param])` is refused as "no such function as i" (issue #10026)."""
    raw = str(tmp_path / "w.raw")
    lines = _write_deck(
        tmp_path,
        _POINT,
        measurements_spec=[_CARD],
        raw_path=raw,
        waveform_vectors=("v(out)", _DEVICE_CURRENT),
    )
    assert f"write {raw} v(out) @m.xdut.m1[id]" in lines


def test_write_keeps_the_native_device_operand_intact(tmp_path):
    raw = str(tmp_path / "w.raw")
    lines = _write_deck(
        tmp_path,
        _POINT,
        measurements_spec=[_CARD],
        raw_path=raw,
        waveform_vectors=("@m.xdut.xbias.m[id]",),
    )
    assert f"write {raw} @m.xdut.xbias.m[id]" in lines


def test_write_dedups_the_two_spellings_of_one_operand(tmp_path):
    raw = str(tmp_path / "w.raw")
    lines = _write_deck(
        tmp_path,
        _POINT,
        measurements_spec=[_CARD],
        raw_path=raw,
        waveform_vectors=(_DEVICE_CURRENT, "@m.xdut.m1[id]"),
    )
    (write,) = [line for line in lines if line.startswith("write ")]
    assert write == f"write {raw} @m.xdut.m1[id]"


def test_measurement_rawfiles_keep_their_own_vectors(tmp_path):
    """Measurement forms that read a rawfile write their own, unaffected."""
    measurements = [{"name": "e", "energy": {"source": "vdd", "voltage": "v(vdd)"}}]
    lines = _write_deck(
        tmp_path,
        _POINT,
        measurements_spec=measurements,
        raw_path=str(tmp_path / "w.raw"),
        waveform_vectors=("v(out)",),
    )
    energy_writes = [line for line in lines if "energy_0.raw" in line]
    assert len(energy_writes) == 1
    assert "v(out)" not in energy_writes[0]


# --------------------------------------------------------------------------- #
# Diagnostics
# --------------------------------------------------------------------------- #


def test_waveform_export_codes_are_post_grading_markers():
    assert sim_waveform_artifact.VECTORS_MISSING_CODE in sim._GRADING_MARKER_CODES
    assert (
        sim_echo_checks.WAVEFORM_VECTORS_UNSUPPORTED_WORKER_CODE
        in sim._GRADING_MARKER_CODES
    )
    assert sim_waveform_artifact.TOO_LARGE_CODE == sim.WAVEFORM_TOO_LARGE_CODE


_LOG = (
    "Warning from checkvalid: vector nope is not available or has zero length.\n"
    "Error during 'write': no writable vector found.\n"
)


def test_missing_vector_maps_ngspice_log_spellings(tmp_path):
    raw = str(tmp_path / "waveform.raw")
    log = (
        "Warning from checkvalid: vector nope is not available or has zero length.\n"
        "Warning from checkvalid: vector vx#branch is not available\n"
        "Warning from checkvalid: vector m.xdut.m1"
        " is not available or has zero length.\n"
    )
    vectors = ("v(a)", "v(nope)", "i(vx)", "@m.xdut.m1[id]", "m.xdut.m1[id]")
    (diag,) = sim_waveform_artifact.missing_vector_diagnostics(vectors, raw, log)
    assert diag["code"] == "waveform_vectors_missing"
    assert diag["severity"] == "warning"
    assert "v(nope), i(vx), m.xdut.m1[id]" in diag["message"]
    assert "@m.xdut.m1[id]" not in diag["message"]
    assert "v(a)" not in diag["message"]


def test_missing_vector_quiet_cases(tmp_path):
    raw = tmp_path / "waveform.raw"
    find = sim_waveform_artifact.missing_vector_diagnostics
    assert find((), str(raw), _LOG) == []
    assert find(("v(nope)",), None, _LOG) == []
    raw.write_text("x")
    assert find(("v(nope)",), str(raw), _LOG) == []


#: ngspice's log for a `write` operand it rejects under a spelling it does not
#: echo back as a vector (the wrapped device current, issue #10026).
_GENERIC_LOG = (
    "Error: no such function as i,\n"
    "    or i(@m.xdut.m1[id]) is not available.\n"
    "Error during 'write': no writable vector found.\n"
)


def test_missing_device_current_maps_its_write_operand(tmp_path):
    """The log names the operand the deck wrote (`@dev[param]`), not the
    artifact spelling the caller listed (issue #10026)."""
    raw = str(tmp_path / "waveform.raw")
    log = (
        "Error: no such parameter nope.\n"
        "Warning from checkvalid: vector @m.xdut.m1[nope] is not available"
        " or has zero length.\n" + _LOG.splitlines()[1] + "\n"
    )
    (diag,) = sim_waveform_artifact.missing_vector_diagnostics(
        ("v(out)", "i(@m.xdut.m1[nope])"), raw, log
    )
    assert diag["code"] == "waveform_vectors_missing"
    assert "i(@m.xdut.m1[nope])" in diag["message"]
    assert "v(out)" not in diag["message"]


@pytest.mark.parametrize("log", [_GENERIC_LOG, _LOG], ids=["generic", "other"])
def test_generic_write_failure_names_the_whole_selection(tmp_path, log):
    """No log spelling matches a requested name -- the wrapped device
    current's, or a vector nothing selected -- but the write's own verdict
    says the selected export failed: the warning still fires (issue #10026)."""
    raw = str(tmp_path / "waveform.raw")
    (diag,) = sim_waveform_artifact.missing_vector_diagnostics(
        ("v(out)", _DEVICE_CURRENT), raw, log
    )
    assert diag["code"] == "waveform_vectors_missing"
    assert diag["severity"] == "warning"
    assert "v(out), i(@m.xdut.m1[id])" in diag["message"]
    assert "no writable vector found" in diag["message"]


def test_generic_write_failure_quiet_cases(tmp_path):
    """A run that never reached the write keeps its own diagnostics alone."""
    raw = tmp_path / "waveform.raw"
    find = sim_waveform_artifact.missing_vector_diagnostics
    aborted = "Error: timestep too small\nsimulation interrupted\n"
    assert find(("v(out)",), str(raw), aborted) == []
    assert find(("v(out)",), None, _GENERIC_LOG) == []
    assert find((), str(raw), _GENERIC_LOG) == []
    raw.write_text("x")
    assert find(("v(out)",), str(raw), _GENERIC_LOG) == []


def test_unmatched_write_failure_through_run_sim(tmp_path, monkeypatch):
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"waveform_vectors": ["v(out)", "i(@m.nope[id])"]},
        raw=None,
        log="vout = 1.0e+00\n" + _GENERIC_LOG,
    )
    assert corner["artifacts"]["raw"] is None
    assert corner["artifacts"]["waveform"] is None
    (diag,) = corner["diagnostics"]
    assert diag["code"] == "waveform_vectors_missing"
    assert "v(out), i(@m.nope[id])" in diag["message"]
    assert corner["status"] == "pass"
    assert corner["measurements"][0]["value"] == 1.0


def test_selected_device_current_echoes_caller_spelling_and_converts(
    tmp_path, monkeypatch
):
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"waveform_vectors": ["V(out)", "I(@M.XDUT.M1[ID])"]},
        raw=_RAW_DEVICE,
    )
    assert corner["diagnostics"] == []
    assert corner["waveform_vectors"] == ["v(out)", _DEVICE_CURRENT]
    waveform = json.loads(Path(corner["artifacts"]["waveform"]).read_text())
    assert [v["name"] for v in waveform["variables"]] == [
        "time",
        "v(out)",
        _DEVICE_CURRENT,
    ]


def test_clear_stale_removes_previous_rawfile(tmp_path):
    raw = tmp_path / "waveform.raw"
    raw.write_text("old")
    sim_waveform_artifact.clear_stale(str(raw))
    assert not raw.exists()
    sim_waveform_artifact.clear_stale(str(raw))  # absent: no error
    sim_waveform_artifact.clear_stale(None)


def test_too_large_hint_under_netlist_omits_save_vectors():
    hint = sim_waveform_artifact.too_large_hint("netlist", ())
    assert "options.waveform_vectors" in hint
    assert "save_vectors" not in hint
    assert "waveform_max_bytes" in hint


def test_too_large_hint_under_all_offers_both():
    hint = sim_waveform_artifact.too_large_hint("all", ())
    assert "options.waveform_vectors" in hint
    assert "options.save_vectors" in hint


def test_too_large_hint_with_a_selection_says_fewer():
    hint = sim_waveform_artifact.too_large_hint("netlist", ("v(a)",))
    assert "fewer options.waveform_vectors" in hint


_RAW = """Title: t
Date: x
Plotname: Transient Analysis
Flags: real
No. Variables: 2
No. Points: 2
Variables:
\t0\ttime\ttime
\t1\tv(out)\tvoltage
Values:
 0\t0.0e+00
\t1.0e+00

 1\t1.0e-06
\t2.0e+00
"""


def _run_fake(tmp_path, monkeypatch, options, *, raw=_RAW, log="vout = 1.0e+00\n"):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [_CARD],
            "options": {"keep_artifacts": True, "waveforms": True, **options},
        },
    )

    def fake_run(cmd, capture_output, text, timeout, cwd=None):
        Path(cmd[cmd.index("-o") + 1]).write_text(log)
        if raw is not None:
            (Path(cwd) / "waveform.raw").write_text(raw)
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    return sim.run_sim(str(request))["corners"][0]


def test_cap_warning_under_netlist_names_waveform_vectors(tmp_path, monkeypatch):
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"save_mode": "netlist", "waveform_max_bytes": len(_RAW) - 1},
    )
    (diag,) = [d for d in corner["diagnostics"] if d["code"] == "waveform_too_large"]
    assert "options.waveform_vectors" in diag["message"]
    assert "save_vectors" not in diag["message"]
    assert corner["status"] == "pass"
    assert "waveform_vectors" not in corner  # absent option: no echo


def test_selected_corner_echoes_selection_and_converts(tmp_path, monkeypatch):
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"waveform_vectors": ["V(out)"], "waveform_max_bytes": len(_RAW)},
    )
    assert corner["waveform_vectors"] == ["v(out)"]
    waveform = json.loads(Path(corner["artifacts"]["waveform"]).read_text())
    assert [v["name"] for v in waveform["variables"]] == ["time", "v(out)"]


def test_unknown_vector_reports_no_stale_waveform(tmp_path, monkeypatch):
    """A stale rawfile from an earlier run in the same corner directory is
    never reported when the selected `write` produced nothing."""
    first = _run_fake(tmp_path, monkeypatch, {"waveform_vectors": ["v(out)"]})
    assert Path(first["artifacts"]["raw"]).is_file()
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"waveform_vectors": ["v(nope)"]},
        raw=None,
        log="vout = 1.0e+00\n" + _LOG,
    )
    assert corner["artifacts"]["raw"] is None
    assert corner["artifacts"]["waveform"] is None
    assert [d["code"] for d in corner["diagnostics"]] == ["waveform_vectors_missing"]
    assert corner["status"] == "pass"
    assert corner["measurements"][0]["value"] == 1.0


# --------------------------------------------------------------------------- #
# Off-host workers
# --------------------------------------------------------------------------- #


def test_build_remote_request_forwards_option():
    request = {"netlist": "b.spice", "options": {"waveform_vectors": ["v(out)"]}}
    shard = sim_remote._build_remote_request(
        request, timeout_s=10.0, keep_artifacts=False, want_waveforms=True
    )
    assert shard["options"]["waveform_vectors"] == ["v(out)"]


def test_older_worker_without_echo_is_flagged():
    request = {"options": {"waveforms": True, "waveform_vectors": ["v(out)"]}}
    report = {
        "corners": [
            {"corner_id": "a", "diagnostics": []},
            {"corner_id": "b", "diagnostics": [], "waveform_vectors": ["v(out)"]},
        ]
    }
    sim_echo_checks.check_runner_option_echoes(request, report)
    old, new = report["corners"]
    (diag,) = old["diagnostics"]
    assert diag["code"] == "waveform_vectors_unsupported_worker"
    assert diag["severity"] == "warning"
    assert new["diagnostics"] == []


def test_echo_check_is_inert_without_the_option():
    report = {"corners": [{"corner_id": "a", "diagnostics": []}]}
    sim_echo_checks.check_runner_option_echoes({"options": {}}, report)
    assert report["corners"][0]["diagnostics"] == []

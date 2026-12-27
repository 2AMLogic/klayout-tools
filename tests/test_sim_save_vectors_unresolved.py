"""`klt sim` diagnoses explicit ``options.save_vectors`` entries ngspice did
not resolve to usable samples (issue #11331).

Reuses `tests/test_sim_save_mode.py`'s conventions: `subprocess.run` is
stubbed, so no ngspice binary is needed. The live counterpart is
`tests/test_sim_save_vectors_live.py`. Kept out of
`tests/test_sim_save_vectors.py`, which sits at its file-size ceiling.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_raw, sim_waveform_artifact
from test_sim_save_mode import _write_body, _write_request

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_CODE = sim_waveform_artifact.SAVE_VECTOR_UNRESOLVED_CODE

_VOUT = {"name": "vout", "spice": ".meas tran vout FIND v(a) AT=1n"}


def _rawfile(*variables: tuple[str, str]) -> str:
    """An ASCII rawfile holding ``time`` plus ``variables`` as ``(name,
    type)`` rows, two points of ``1.0`` -- the layout ngspice 47 writes."""
    lines = [
        "Title: t",
        "Date: x",
        "Plotname: Transient Analysis",
        "Flags: real",
        f"No. Variables: {len(variables) + 1}",
        "No. Points: 2",
        "Variables:",
        "\t0\ttime\ttime",
        *(f"\t{i}\t{name}\t{kind}" for i, (name, kind) in enumerate(variables, 1)),
        "Values:",
    ]
    for point in range(2):
        lines.append(f" {point}\t{point}.0e+00")
        lines.extend(["\t1.0e+00"] * len(variables))
        lines.append("")
    return "\n".join(lines) + "\n"


#: ngspice 47's variable table for the issue's PDK-free probe: `save v(a)
#: @x1.m1[id] i(x1.vsense) @m.x1.m1[id] i(v.x1.vsense)`. The misspelt device
#: parameter is a zero-filled ``dims=0`` placeholder, the misspelt source
#: current is absent from the table altogether, and nothing in the log
#: says so.
_RESOLVED_DEVICE = ("i(@m.x1.m1[id])", "current")
_PLACEHOLDER = ("i(@x1.m1[id])", "current dims=0")
_SOURCE_CURRENT = ("i(v.x1.vsense)", "current")
_RAW = _rawfile(_RESOLVED_DEVICE, _PLACEHOLDER, ("v(a)", "voltage"), _SOURCE_CURRENT)
#: The same table with the misspelt parameter listed as a real vector.
_ZERO_PLACEHOLDER_RAW = _rawfile(
    _RESOLVED_DEVICE, ("i(@x1.m1[id])", "current"), ("v(a)", "voltage"), _SOURCE_CURRENT
)
#: A selected export of `v(a)` and the resolved device current only.
_NO_PLACEHOLDER_RAW = _rawfile(_RESOLVED_DEVICE, ("v(a)", "voltage"), _SOURCE_CURRENT)

_SAVE = (
    "v(a)",
    "@x1.m1[id]",
    "i(x1.vsense)",
    "@m.x1.m1[id]",
    "i(v.x1.vsense)",
)

_LOG = "vout = 1.0e+00\n"

#: ngspice 47's log when the misspelt device parameter is the only one that
#: could have resolved: the whole-plot `write` refuses and no rawfile appears.
_REFUSED_LOG = _LOG + (
    "Warning from checkvalid: vector @m.m1[id] is not available"
    " or has zero length.\n"
    "Error during 'write': no writable vector found.\n"
)

_VOUT = {"name": "vout", "spice": ".meas tran vout FIND v(a) AT=1n"}


# --------------------------------------------------------------------------- #
# sim_raw.read_rawfile_variable_table
# --------------------------------------------------------------------------- #


def test_variable_table_separates_placeholders_from_zero_valued_vectors(tmp_path):
    raw = tmp_path / "waveform.raw"
    raw.write_text(_RAW)
    names, empty = sim_raw.read_rawfile_variable_table(str(raw))
    assert names == {
        "time",
        "i(@m.x1.m1[id])",
        "i(@x1.m1[id])",
        "v(a)",
        "i(v.x1.vsense)",
    }
    assert empty == {"i(@x1.m1[id])"}


def test_variable_table_genuine_zero_current_is_not_empty(tmp_path):
    raw = tmp_path / "waveform.raw"
    raw.write_text(_ZERO_PLACEHOLDER_RAW)
    _, empty = sim_raw.read_rawfile_variable_table(str(raw))
    assert empty == set()


@pytest.mark.parametrize(
    "text",
    [
        "ngspice-47 done\n",
        _RAW.split("Values:")[0],
        _RAW.split("\t2\t")[0] + "Values:\n",
    ],
    ids=["not-a-rawfile", "cut-off-before-values", "short-of-declared-count"],
)
def test_incomplete_table_is_unknown_not_empty(tmp_path, text):
    """A damaged artifact must not read as "every entry is misspelt"."""
    raw = tmp_path / "waveform.raw"
    raw.write_text(text)
    with pytest.raises(sim.SimError, match="incomplete rawfile"):
        sim_raw.read_rawfile_variable_table(str(raw))
    assert _find(("v(a)", "i(x1.vsense)"), str(raw)) == []


def test_variable_table_skips_a_short_variables_row(tmp_path):
    """A row too short to carry a name (a stray index or blank line in the
    table) contributes nothing rather than raising."""
    raw = tmp_path / "waveform.raw"
    raw.write_text(
        "Title: t\nPlotname: Transient Analysis\nNo. Variables: 2\nVariables:\n"
        "\t0\ttime\ttime\n"
        "\t1\n"
        "\n"
        "\t1\tv(a)\tvoltage\n"
        "Values:\n 0\t0.0e+00\n\t1.0e+00\n"
    )
    names, empty = sim_raw.read_rawfile_variable_table(str(raw))
    assert names == {"time", "v(a)"}
    assert empty == set()


def test_variable_table_of_an_unopenable_path_raises_sim_error(tmp_path):
    with pytest.raises(sim.SimError, match="could not read rawfile"):
        sim_raw.read_rawfile_variable_table(str(tmp_path))


def test_variable_table_reads_only_the_header(tmp_path):
    """The `Values:` body is never scanned, so an oversized rawfile costs
    no more than its header."""
    raw = tmp_path / "waveform.raw"
    raw.write_text(_RAW + "garbage that is not a point\n" * 1000)
    names, empty = sim_raw.read_rawfile_variable_table(str(raw))
    assert len(names) == 5
    assert empty == {"i(@x1.m1[id])"}


# --------------------------------------------------------------------------- #
# sim_waveform_artifact.unresolved_save_vector_diagnostics
# --------------------------------------------------------------------------- #


def _find(save_vectors, raw_path, log=_LOG, waveform_vectors=()):
    return sim_waveform_artifact.unresolved_save_vector_diagnostics(
        save_vectors, waveform_vectors, raw_path, log
    )


def _write_raw(tmp_path, text=_RAW) -> str:
    raw = tmp_path / "waveform.raw"
    raw.write_text(text)
    return str(raw)


def test_issue_probe_names_the_absent_and_the_placeholder_selectors(tmp_path):
    diags = _find(_SAVE, _write_raw(tmp_path))
    assert [d["code"] for d in diags] == [_CODE, _CODE]
    assert {d["severity"] for d in diags} == {"warning"}
    absent, placeholder = diags
    assert absent["message"].startswith("options.save_vectors names i(x1.vsense),")
    assert "absent from waveform.raw" in absent["message"]
    assert placeholder["message"].startswith("options.save_vectors names @x1.m1[id],")
    assert "zero-filled empty placeholder" in placeholder["message"]
    assert "dims=0" in placeholder["message"]
    for diag in diags:
        assert "measurements are unaffected" in diag["message"]
        assert "native names" in diag["message"]
    assert not any(
        name in diag["message"]
        for diag in diags
        for name in ("@m.x1.m1[id]", "i(v.x1.vsense)", "v(a)")
    )


@pytest.mark.parametrize(
    "listed",
    ["@m.x1.m1[id]", "i(@m.x1.m1[id])", "v(@m.x1.m1[id])"],
    ids=["bare", "current", "voltage"],
)
def test_device_parameter_matches_every_spelling_ngspice_lists_it_under(
    tmp_path, listed
):
    raw = _write_raw(
        tmp_path,
        _rawfile(
            (listed, "current"), _PLACEHOLDER, ("v(a)", "voltage"), _SOURCE_CURRENT
        ),
    )
    assert _find(("v(a)", "@m.x1.m1[id]"), raw) == []


def test_artifact_spelling_of_a_device_current_matches_the_plot_name(tmp_path):
    assert _find(("i(@m.x1.m1[id])",), _write_raw(tmp_path)) == []


def test_genuine_zero_valued_vectors_are_not_flagged(tmp_path):
    """A zero-valued vector ngspice lists without ``dims=0`` is a signal; only
    the genuinely absent selector is still reported."""
    raw = _write_raw(tmp_path, _ZERO_PLACEHOLDER_RAW)
    (diag,) = _find(_SAVE, raw)
    assert diag["message"].startswith("options.save_vectors names i(x1.vsense),")
    assert "@x1.m1[id]" not in diag["message"]


def test_quiet_cases(tmp_path):
    raw = tmp_path / "waveform.raw"
    assert _find((), str(raw)) == []
    assert _find(_SAVE, None) == []
    # A run that never reached its write keeps its own diagnostics alone.
    assert _find(("v(a)",), str(raw), "Error: timestep too small\n") == []
    # A selected write that produced nothing is issue #10026's to report.
    assert _find(("v(a)", "@x1.m1[id]"), str(raw), waveform_vectors=("v(a)",)) == []


def test_unreadable_rawfile_is_not_evidence(tmp_path, monkeypatch):
    def boom(raw_path):
        raise sim.SimError("could not read rawfile")

    monkeypatch.setattr(sim_waveform_artifact, "read_rawfile_variable_table", boom)
    assert _find(_SAVE, _write_raw(tmp_path)) == []


def test_selected_export_checks_only_what_it_exports(tmp_path):
    """Under `options.waveform_vectors` the rawfile holds the selection, so
    a saved vector that is merely unexported is absent by design."""
    raw = _write_raw(tmp_path, _NO_PLACEHOLDER_RAW)
    export = ("v(a)", "@m.x1.m1[id]")
    assert (
        _find(("v(a)", "@x1.m1[id]", "i(x1.vsense)"), raw, waveform_vectors=export)
        == []
    )
    (diag,) = _find(("v(a)", "i(x1.vsense)"), raw, waveform_vectors=("i(x1.vsense)",))
    assert diag["message"].startswith("options.save_vectors names i(x1.vsense),")
    assert "absent from waveform.raw" in diag["message"]


def test_selected_export_with_no_common_selector_is_silent(tmp_path):
    raw = _write_raw(tmp_path, _rawfile())
    assert _find(("v(a)",), raw, waveform_vectors=("i(v.x1.vsense)",)) == []


def test_refused_whole_plot_write_names_the_log_operand(tmp_path):
    """No rawfile at all: the log names the entry ngspice refused."""
    raw = str(tmp_path / "waveform.raw")
    (diag,) = _find(("v(a)", "@m.m1[id]", "i(v.x1.vsense)"), raw, _REFUSED_LOG)
    assert diag["code"] == _CODE
    assert diag["severity"] == "warning"
    assert diag["message"].startswith("options.save_vectors names @m.m1[id],")
    assert "not available or has zero length" in diag["message"]
    assert "wrote no waveform.raw" in diag["message"]


@pytest.mark.parametrize("selector", ["i(@m.m1[id])", "@m.m1[id]"])
def test_refused_write_matches_both_device_spellings(tmp_path, selector):
    raw = str(tmp_path / "waveform.raw")
    (diag,) = _find(("v(a)", selector), raw, _REFUSED_LOG)
    assert selector in diag["message"]


def test_refused_write_leaves_unnamed_entries_alone(tmp_path):
    """ngspice names one refused operand per failed write; an entry the log
    does not name is not guessed at."""
    raw = str(tmp_path / "waveform.raw")
    assert _find(("v(a)", "@x1.m1[gm]"), raw, _REFUSED_LOG) == []
    assert _find(("v(a)", "@m.m1[id]"), raw, _LOG) == []


# --------------------------------------------------------------------------- #
# through run_sim
# --------------------------------------------------------------------------- #


def _run_fake(tmp_path, monkeypatch, options, *, raw=_RAW, log=_LOG, measurement=_VOUT):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 10n"},
            "measurements": [measurement],
            "options": {"waveforms": True, **options},
        },
    )

    def fake_run(cmd, capture_output, text, timeout, cwd=None):
        Path(cmd[cmd.index("-o") + 1]).write_text(log)
        if raw is not None:
            (Path(cwd) / "waveform.raw").write_text(raw)
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    return sim.run_sim(str(request))["corners"][0]


def test_issue_request_passes_with_a_warning_per_unresolved_form(tmp_path, monkeypatch):
    corner = _run_fake(
        tmp_path, monkeypatch, {"keep_artifacts": True, "save_vectors": list(_SAVE)}
    )
    assert corner["status"] == "pass"
    assert corner["engine_exit_code"] == 0
    assert [d["code"] for d in corner["diagnostics"]] == [_CODE, _CODE]
    assert "i(x1.vsense)," in corner["diagnostics"][0]["message"]
    assert "@x1.m1[id]," in corner["diagnostics"][1]["message"]
    assert corner["measurements"][0]["status"] == "pass"
    # Waveform JSON compatibility: the artifact is unchanged, placeholder
    # column and all.
    waveform = json.loads(Path(corner["artifacts"]["waveform"]).read_text())
    assert [v["name"] for v in waveform["variables"]] == [
        "time",
        "i(@m.x1.m1[id])",
        "i(@x1.m1[id])",
        "v(a)",
        "i(v.x1.vsense)",
    ]
    assert set(waveform["variables"][0]) == {"index", "name", "type"}


def test_warning_is_attached_without_kept_artifacts(tmp_path, monkeypatch):
    corner = _run_fake(
        tmp_path, monkeypatch, {"keep_artifacts": False, "save_vectors": list(_SAVE)}
    )
    assert corner["artifacts"]["waveform"] is None
    assert [d["code"] for d in corner["diagnostics"]] == [_CODE, _CODE]


def test_resolved_selectors_add_no_diagnostic(tmp_path, monkeypatch):
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"save_vectors": ["v(a)", "@m.x1.m1[id]", "i(v.x1.vsense)"]},
    )
    assert corner["diagnostics"] == []
    assert corner["status"] == "pass"


def test_measurement_added_vectors_are_not_checked(tmp_path, monkeypatch):
    """Only the caller's explicit entries are: a measurement's own vector is
    reported by that measurement. Here the deck's `save` card gains
    `v(x1.d)` for the `.meas`, the fake rawfile lacks it, and the corner
    says so through the measurement alone."""
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"save_vectors": ["@m.x1.m1[id]"]},
        measurement={"name": "vd", "spice": ".meas tran vd FIND v(x1.d) AT=1n"},
    )
    assert [d["code"] for d in corner["diagnostics"]] == ["measurement"]
    assert corner["measurements"][0]["status"] == "error"


def test_refused_write_through_run_sim(tmp_path, monkeypatch):
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {"keep_artifacts": True, "save_vectors": ["v(a)", "@m.m1[id]"]},
        raw=None,
        log=_REFUSED_LOG,
    )
    assert corner["status"] == "pass"
    assert corner["artifacts"]["raw"] is None
    assert corner["artifacts"]["waveform"] is None
    (diag,) = corner["diagnostics"]
    assert diag["code"] == _CODE
    assert "@m.m1[id]" in diag["message"]


def test_selected_subset_through_run_sim_does_not_flag_unexported_entries(
    tmp_path, monkeypatch
):
    corner = _run_fake(
        tmp_path,
        monkeypatch,
        {
            "save_vectors": list(_SAVE),
            "waveform_vectors": ["v(a)", "@m.x1.m1[id]"],
        },
        raw=_NO_PLACEHOLDER_RAW,
    )
    assert corner["diagnostics"] == []
    assert corner["status"] == "pass"


def test_without_waveforms_nothing_is_checked(tmp_path, monkeypatch):
    """The saved set is only observable in a waveform; without one, a vector
    a measurement needs is that measurement's own report."""
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 10n"},
            "measurements": [_VOUT],
            "options": {"save_vectors": list(_SAVE)},
        },
    )

    def fake_run(cmd, capture_output, text, timeout, cwd=None):
        Path(cmd[cmd.index("-o") + 1]).write_text(_LOG)
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    corner = sim.run_sim(str(request))["corners"][0]
    assert corner["diagnostics"] == []
    assert corner["status"] == "pass"


# --------------------------------------------------------------------------- #
# grading vocabulary
# --------------------------------------------------------------------------- #


def test_code_is_a_post_grading_marker():
    assert _CODE == "save_vector_unresolved"
    assert _CODE in sim._GRADING_MARKER_CODES
    assert _CODE not in sim.DIAGNOSTIC_CODES


def test_fail_on_diagnostic_naming_it_is_rejected(tmp_path, monkeypatch):
    with pytest.raises(sim.SimError, match="emitted, never selectable") as excinfo:
        _run_fake(
            tmp_path,
            monkeypatch,
            {"save_vectors": list(_SAVE), "fail_on_diagnostic": [_CODE]},
        )
    assert _CODE in str(excinfo.value)

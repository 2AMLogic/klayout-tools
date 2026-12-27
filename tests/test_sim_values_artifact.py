"""`artifacts.values`: a kept corner's values, independent of its log's bytes.

The bytes of `ngspice.log` depend on the runner's `klt` version (0.10.0 added
the `klt_expr_begin` / `klt_expr_end` framing, #7794), so a hash pinned to a
log stops reproducing after a runner upgrade even when every value is
identical (#11324). A kept corner with measurements now also writes
`values.json`, serialized from the graded results alone, and lists it under
`artifacts.values`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim, sim_resume_engine
from klayout_tools import sim_values_artifact as sva
from klayout_tools.cli import main

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

MEASUREMENTS = [
    {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=500n"},
    {"name": "peak", "expr": "vecmax(v(out))"},
]
BODY = "Vdd vdd 0 DC 1\nR1 vdd out 1k\nC1 out 0 1n\n"
SLUG = "default_novdd_27C"

# The same corner as a 0.9.0 runner and a 0.10.0 runner print it: equal
# values, different banner, deck path and expression framing.
_MEAS = "\n  Measurements for Transient Analysis\nvout            =  5.00000e-01\n"
_UNFRAMED_LOG = (
    "** ngspice-46 : Circuit level simulation program\n"
    "\nCircuit: * klt sim -- generated corner deck, do not edit\n"
    "\nDoing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    f"\nNo. of Data Rows : 108\n{_MEAS}"
    "\npeak = 5.000000e-01\nngspice-46 done\n"
)
_FRAMED_LOG = (
    "** ngspice-47 : Circuit level simulation program\n"
    "\nCircuit: * klt sim -- generated corner deck, do not edit\n"
    "deck: {deck}\n"
    "\nDoing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    f"\nNo. of Data Rows : 108\n{_MEAS}"
    "\nklt_expr_begin peak\npeak = 5.000000e-01\nklt_expr_end\nngspice-47 done\n"
)


def _row(name, value, **extra):
    return {"name": name, "value": value, "unit": "V", "status": "pass", **extra}


def _sample():
    return [
        _row("zeta", 0.5, margin=0.09999999999999998, step="s2"),
        _row("alpha", None, status="error"),
        _row("Beta", 1.2345678901234567e-308),
    ]


def _request(tmp_path, measurements, *, kept=True):
    (tmp_path / "body.spice").write_text(BODY)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": measurements,
                "options": {"keep_artifacts": kept},
            }
        )
    )
    return path


# ------------------------------------------------------------- serialization


def test_serialize_sorts_by_name_and_writes_names_and_values_alone():
    text = sva.serialize(_sample()).decode()
    assert json.loads(text) == {
        "format": "klt_sim_values",
        "format_version": 1,
        "values": {"alpha": None, "Beta": 1.2345678901234567e-308, "zeta": 0.5},
    }
    # Unicode code point order, whatever the declared order or case.
    assert text.index('"Beta"') < text.index('"alpha"') < text.index('"zeta"')
    assert text.endswith("}\n") and "\r" not in text and text.isascii()
    for volatile in ("unit", "status", "margin", "step", '"V"', "pass", "error"):
        assert volatile not in text


@pytest.mark.parametrize(
    "value",
    [0.1, 5e-324, 1e-300, 1.7976931348623157e308, 1e22, 0.09999999999999998, 2.0],
)
def test_serialize_keeps_every_digit_the_report_carries(value):
    (line,) = [
        line
        for line in sva.serialize([_row("v", value)]).decode().splitlines()
        if '"v"' in line
    ]
    number = line.partition(":")[2].strip().rstrip(",")
    assert number == json.dumps(value)  # the report's own spelling of the value
    assert float(number) == value


def test_serialize_writes_null_for_no_value_and_tokens_for_non_finite():
    rows = [
        _row("none", None),
        _row("nan", float("nan")),
        _row("inf", float("inf")),
        _row("ninf", -float("inf")),
    ]
    assert sva.serialize(rows) == (
        b"{\n"
        b'  "format": "klt_sim_values",\n'
        b'  "format_version": 1,\n'
        b'  "values": {\n'
        b'    "inf": "Infinity",\n'
        b'    "nan": "NaN",\n'
        b'    "ninf": "-Infinity",\n'
        b'    "none": null\n'
        b"  }\n"
        b"}\n"
    )
    strict = json.loads(
        sva.serialize(rows), parse_constant=lambda token: pytest.fail(token)
    )
    assert strict["values"]["none"] is None


def test_serialize_refuses_what_an_object_cannot_hold():
    with pytest.raises(ValueError, match="'vout' is declared more than once"):
        sva.serialize([_row("vout", 1.0), _row("vout", 2.0)])
    with pytest.raises(TypeError, match="is not a string"):
        sva.serialize([_row(7, 1.0)])
    with pytest.raises(TypeError, match="neither a number nor null"):
        sva.serialize([_row("v", [1.0])])
    with pytest.raises(TypeError, match="neither a number nor null"):
        sva.serialize([_row("v", True)])


def test_a_corner_without_measurements_serializes_an_empty_table():
    assert json.loads(sva.serialize([])) == {
        "format": "klt_sim_values",
        "format_version": 1,
        "values": {},
    }


def test_the_serialization_is_pinned_to_its_format_version():
    golden = {
        1: (
            b"{\n"
            b'  "format": "klt_sim_values",\n'
            b'  "format_version": 1,\n'
            b'  "values": {\n'
            b'    "Beta": 1.2345678901234567e-308,\n'
            b'    "alpha": null,\n'
            b'    "zeta": 0.5\n'
            b"  }\n"
            b"}\n"
        )
    }
    assert sva.FORMAT_VERSION in golden, (
        f"format {sva.FORMAT_VERSION} has no golden bytes: add them here when "
        "the serialization changes; never keep old bytes under a new version "
        "nor change the bytes under an old one"
    )
    assert (
        json.loads(golden[sva.FORMAT_VERSION])["format_version"] == sva.FORMAT_VERSION
    )
    assert sva.serialize(_sample()) == golden[sva.FORMAT_VERSION]


# ------------------------------------------------------- a kept local corner


def _run_kept(tmp_path, monkeypatch, log_text, *, out="out"):
    artifacts = tmp_path / out
    _stub_subprocess_run(
        monkeypatch, log_text=log_text.format(deck=artifacts / SLUG / "corner.cir")
    )
    report = sim.run_sim(
        str(_request(tmp_path, MEASUREMENTS)), artifacts_dir=str(artifacts)
    )
    (corner,) = report["corners"]
    return corner, artifacts


def _values_path(corner, artifacts):
    path = Path(corner["artifacts"]["values"])
    assert path == artifacts / SLUG / sva.FILENAME
    return path


def test_a_kept_corner_writes_its_values_beside_the_log(tmp_path, monkeypatch):
    corner, artifacts = _run_kept(tmp_path, monkeypatch, _FRAMED_LOG)

    path = _values_path(corner, artifacts)
    assert path.is_file() and path.parent == Path(corner["artifacts"]["log"]).parent
    assert json.loads(path.read_bytes())["values"] == {"peak": 0.5, "vout": 0.5}
    assert {m["name"]: m["value"] for m in corner["measurements"]} == {
        "peak": 0.5,
        "vout": 0.5,
    }
    assert corner["diagnostics"] == [] and corner["status"] == "pass"
    assert sorted(corner["artifacts"]) == ["deck", "log", "raw", "values", "waveform"]


def test_logs_that_differ_only_in_framing_give_identical_values_artifacts(
    tmp_path, monkeypatch
):
    unframed, dir_a = _run_kept(tmp_path, monkeypatch, _UNFRAMED_LOG, out="runner-0.9")
    framed, dir_b = _run_kept(tmp_path, monkeypatch, _FRAMED_LOG, out="runner-0.10")

    log_a = Path(unframed["artifacts"]["log"]).read_bytes()
    log_b = Path(framed["artifacts"]["log"]).read_bytes()
    assert log_a != log_b  # what a hash-pinned manifest cannot survive
    assert b"klt_expr_begin" in log_b and str(dir_b).encode() in log_b
    assert b"klt_expr_begin" not in log_a
    assert (
        _values_path(unframed, dir_a).read_bytes()
        == _values_path(framed, dir_b).read_bytes()
    )
    assert str(dir_b) not in _values_path(framed, dir_b).read_text()


def test_one_changed_value_changes_the_bytes(tmp_path, monkeypatch):
    _, dir_a = _run_kept(tmp_path, monkeypatch, _FRAMED_LOG)
    changed = _FRAMED_LOG.replace("peak = 5.000000e-01", "peak = 5.000001e-01")
    corner, dir_b = _run_kept(tmp_path, monkeypatch, changed, out="changed")

    before = (dir_a / SLUG / sva.FILENAME).read_bytes()
    after = _values_path(corner, dir_b).read_bytes()
    assert before != after
    assert json.loads(after)["values"] == {"peak": 0.5000001, "vout": 0.5}


@pytest.mark.parametrize(
    ("measurements", "kept"),
    [(MEASUREMENTS, False), ([], True)],
    ids=["not-kept", "no-measurements"],
)
def test_no_values_artifact_without_kept_artifacts_or_measurements(
    tmp_path, monkeypatch, measurements, kept
):
    _stub_subprocess_run(monkeypatch, log_text=_FRAMED_LOG)
    artifacts = tmp_path / "out"
    report = sim.run_sim(
        str(_request(tmp_path, measurements, kept=kept)), artifacts_dir=str(artifacts)
    )

    (corner,) = report["corners"]
    assert "values" not in corner["artifacts"]
    assert (corner["artifacts"]["log"] is None) is not kept
    assert list(artifacts.rglob(sva.FILENAME)) == []


def test_an_unwritable_values_artifact_is_a_post_grading_warning(tmp_path, monkeypatch):
    def fail(measurements):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sva, "serialize", fail)
    corner, artifacts = _run_kept(tmp_path, monkeypatch, _FRAMED_LOG)

    assert corner["artifacts"]["values"] is None
    assert not (artifacts / SLUG / sva.FILENAME).exists()
    (warning,) = corner["diagnostics"]
    assert (warning["severity"], warning["code"]) == ("warning", sva.WRITE_FAILED_CODE)
    assert warning["message"] == (
        "could not write the values artifact values.json: [Errno 28] "
        "No space left on device"
    )
    assert corner["status"] == "pass"
    # Emitted after grading, so naming it in fail_on_diagnostic is an error.
    assert sva.WRITE_FAILED_CODE in sim._GRADING_MARKER_CODES
    assert sva.WRITE_FAILED_CODE not in sim.DIAGNOSTIC_CODES


def test_a_resume_does_not_list_values_another_run_overwrote(tmp_path, monkeypatch):
    out = tmp_path / "out"
    measurements = [MEASUREMENTS[1]]  # `peak`
    request = _request(tmp_path, measurements)
    sweep = json.loads(request.read_text())
    sweep["corners"] = {"temperature_c": [0, 10, 20]}
    request.write_text(json.dumps(sweep))
    _stub_subprocess_run(monkeypatch, log_text="peak = 1.000000e+00\n")
    # A stubbed engine has no binary to hash, and resume refuses an unknown one.
    identity = {"ngspice_binary": "ngspice", "binary_sha256": "0" * 64}
    identity["version_banner"] = "ngspice-99"
    monkeypatch.setattr(
        sim_resume_engine, "local_engine_identity", lambda binary: identity
    )
    # Interrupt the sweep: its first two corners reach the checkpoint.
    real_run_corner = sim._run_corner

    def interrupted(**kwargs):
        if kwargs["point"].temperature_c == 20:
            raise KeyboardInterrupt
        return real_run_corner(**kwargs)

    monkeypatch.setattr(sim, "_run_corner", interrupted)
    options = dict(artifacts_dir=str(out), resume=True, backend="local")
    with pytest.raises(KeyboardInterrupt):
        sim.run_sim(str(request), **options)
    monkeypatch.setattr(sim, "_run_corner", real_run_corner)

    # A second kept run of the first corner writes the same file.
    sweep["corners"] = {"temperature_c": [0]}
    probe = tmp_path / "probe.json"
    probe.write_text(json.dumps(sweep))
    _stub_subprocess_run(monkeypatch, log_text="peak = 2.000000e+00\n")
    (other,) = sim.run_sim(str(probe), artifacts_dir=str(out))["corners"]
    overwritten = Path(other["artifacts"]["values"])
    assert json.loads(overwritten.read_bytes())["values"] == {"peak": 2.0}

    _stub_subprocess_run(monkeypatch, log_text="peak = 1.000000e+00\n")
    report = sim.run_sim(str(request), **options)

    assert report["environment"]["resume"]["resumed_corners"] == 2
    stale, reused, fresh = report["corners"]
    assert stale["measurements"][0]["value"] == 1.0
    assert stale["artifacts"]["values"] is None
    assert json.loads(overwritten.read_bytes())["values"] == {"peak": 2.0}
    for corner in (reused, fresh):
        path = Path(corner["artifacts"]["values"])
        assert path.read_bytes() == sva.serialize(corner["measurements"])


def test_a_replayed_corner_keeps_only_the_values_file_that_is_still_its_own(tmp_path):
    def corner(path, **extra):
        return {"measurements": [_row("v", 1.0)], "artifacts": {"values": path}} | extra

    own = tmp_path / "own.json"
    own.write_bytes(sva.serialize([_row("v", 1.0)]))
    other = tmp_path / "other.json"
    other.write_bytes(sva.serialize([_row("v", 2.0)]))
    unserializable = corner(str(own), measurements=[_row("v", [1.0])])
    unmeasured = {"artifacts": {"values": str(own)}}
    older = {"measurements": [], "artifacts": {}}
    corners = [
        corner(str(own)),
        corner(str(other)),
        corner(str(tmp_path / "gone.json")),
        corner(None),
        unserializable,
        unmeasured,
        older,
    ]

    sva.retain_unchanged(corners)

    assert [c["artifacts"].get("values") for c in corners] == [
        str(own),
        *[None] * 6,
    ]
    assert "values" not in older["artifacts"]


@pytest.mark.parametrize("kept", [True, False])
def test_corner_ids_sharing_a_directory_are_refused_only_when_kept(
    tmp_path, monkeypatch, capsys, kept
):
    # `.` slugs to `p`, so both bundles name `revp1_novdd_27C`: the second
    # corner's `values.json` would replace the one the first corner lists.
    _stub_subprocess_run(monkeypatch, log_text="peak = 5.000000e-01\n")
    (tmp_path / "body.spice").write_text(BODY)
    (tmp_path / "models.lib").write_text(".lib low\n.endl\n.lib high\n.endl\n")
    processes = [
        {"name": "rev.1", "sections": ["low"]},
        {"name": "revp1", "sections": ["high"]},
    ]
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "models": {"lib": "models.lib"},
                "corners": {"process": processes},
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [{"name": "peak", "expr": "vecmax(v(out))"}],
                "options": {"keep_artifacts": kept},
            }
        )
    )
    out = tmp_path / "out"

    code = main(
        ["sim", str(request), "--backend", "local", "--outdir", str(out)]
        + ["--format", "json"]
    )

    captured = capsys.readouterr()
    if kept:
        assert code == 1
        message = captured.out + captured.err
        assert "'rev.1/novdd/27C' and 'revp1/novdd/27C'" in message
        assert "'revp1_novdd_27C'" in message
        assert not list(out.rglob("*"))  # refused before anything was written
    else:
        assert code == 0
        assert [c["status"] for c in json.loads(captured.out)["corners"]] == [
            "pass",
            "pass",
        ]


@SKIP_NO_NGSPICE
def test_a_real_corner_writes_the_values_its_report_carries(tmp_path, capsys):
    (tmp_path / "body.spice").write_text(
        ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nR2 out 0 1k\n"
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "10n 1u"},
                "measurements": [
                    {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=500n"},
                    {"name": "peak", "expr": "vecmax(v(out))"},
                    {"name": "gone", "expr": "v(nonexistent)"},
                ],
                "options": {"keep_artifacts": True},
            }
        )
    )
    code = main(
        ["sim", str(request), "--outdir", str(tmp_path / "out"), "--format", "json"]
    )
    report = json.loads(capsys.readouterr().out)
    (corner,) = report["corners"]
    path = Path(corner["artifacts"]["values"])
    assert code == 4 and corner["status"] == "error"
    assert json.loads(path.read_bytes())["values"] == {
        m["name"]: m["value"] for m in corner["measurements"]
    }
    assert "klt_expr_begin peak" in Path(corner["artifacts"]["log"]).read_text()

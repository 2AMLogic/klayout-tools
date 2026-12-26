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

from helpers.subprocess_fakes import (
    _stub_subprocess_run,
    fake_completed,
    uploaded_request_of,
)
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import remote_transport, sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_corner_recovery as recovery
from klayout_tools import sim_values_artifact as sva
from klayout_tools.cli import main
from test_sim import (
    _base_remote_request,
    _install_fake_remote_transport,
    _write_body,
    _write_request,
)
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _shard_resume_fixture,
    _sim_report,
    _status,
)
from test_sim_batch_corner_recovery import setup_job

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


# -------------------------------------------------------- batch installation

REMOTE = "/var/tmp/eda-job-1/outputs/artifacts"
VALUES_BYTES = sva.serialize([_row("vdd", 1.8)])


def _corner(slug="tt_27C", **artifacts):
    return {
        "corner_id": slug,
        "status": "pass",
        "diagnostics": [],
        "artifacts": {
            "log": None,
            "raw": None,
            "waveform": None,
            "deck": None,
            **artifacts,
        },
    }


def _install(tmp_path, corners, files):
    local = tmp_path / "local"
    collected = tmp_path / "collected"
    for name, content in files.items():
        path = collected / "artifacts" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    sb._install_batch_artifacts(
        corners, collected_dir=str(collected), artifacts_dir=str(local)
    )
    return local


def test_install_copies_the_values_artifact_and_points_the_report_at_it(tmp_path):
    corner = _corner(values=f"{REMOTE}/tt_27C/{sva.FILENAME}")
    local = _install(tmp_path, [corner], {f"tt_27C/{sva.FILENAME}": VALUES_BYTES})

    path = Path(corner["artifacts"]["values"])
    assert path == local / "tt_27C" / sva.FILENAME and path.read_bytes() == VALUES_BYTES
    assert [
        d for d in corner["diagnostics"] if d["code"] != "engine_log_not_retained"
    ] == []


def test_a_values_file_absent_from_the_collection_is_not_listed(tmp_path):
    local = tmp_path / "local"
    stale = local / "tt_27C" / sva.FILENAME
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier job's values")
    corner = _corner(values=f"{REMOTE}/tt_27C/{sva.FILENAME}")
    sb._install_batch_artifacts(
        [corner],
        collected_dir=str(tmp_path / "collected"),
        artifacts_dir=str(local),
    )

    assert corner["artifacts"]["values"] is None
    assert stale.read_bytes() == b"an earlier job's values"  # left as it was


@pytest.mark.parametrize(
    "reported",
    [None, f"{REMOTE}/../elsewhere/{sva.FILENAME}"],
    ids=["null", "off-tree"],
)
def test_a_values_path_that_cannot_be_checked_is_not_listed(tmp_path, reported):
    corner = _corner(log=f"{REMOTE}/tt_27C/ngspice.log", values=reported)
    local = _install(tmp_path, [corner], {"tt_27C/ngspice.log": b"log"})

    assert corner["artifacts"]["values"] is None
    assert corner["artifacts"]["log"] == str(local / "tt_27C" / "ngspice.log")


def test_nothing_collected_lists_no_values_path(tmp_path):
    corner = _corner(values=f"{REMOTE}/tt_27C/{sva.FILENAME}")
    sb._install_batch_artifacts(
        [corner],
        collected_dir=str(tmp_path / "collected"),
        artifacts_dir=str(tmp_path / "local"),
    )
    assert corner["artifacts"]["values"] is None
    assert not (tmp_path / "local").exists()


def test_a_runner_that_predates_the_feature_leaves_no_values_key(tmp_path):
    corner = _corner()
    _install(tmp_path, [corner], {"tt_27C/ngspice.log": b"log"})

    assert set(corner["artifacts"]) == {"log", "raw", "waveform", "deck"}


# ------------------------------------------------- batch end to end (fakes)


def _shards_with_values(tmp_path, monkeypatch):
    """`_shard_resume_fixture`'s two fake shards, each report also listing a
    values artifact that the job's collected `outputs/` carries."""
    runner, fleet, _ = _shard_resume_fixture(tmp_path, monkeypatch)
    inner = sb._run_subprocess

    def with_values(argv, timeout_s):
        result = inner(argv, timeout_s)  # the fixture registers the shard's report
        captured = uploaded_request_of(argv)
        if captured is not None:
            outputs = runner.outputs_by_job[captured[1]]
            document = json.loads(outputs["report.json"])
            for corner in document["corners"]:
                corner["artifacts"]["values"] = _worker_values_path(corner)
                outputs[_collected_values_path(corner)] = VALUES_BYTES.decode()
            outputs["report.json"] = json.dumps(document)
        return result

    monkeypatch.setattr(sb, "_run_subprocess", with_values)
    return runner, fleet


def test_a_sharded_kept_run_lists_each_values_artifact_locally(tmp_path, monkeypatch):
    _, fleet = _shards_with_values(tmp_path, monkeypatch)

    corners, _, environment = fleet(keep_artifacts=True)

    assert len(corners) == 4 and len(environment["fleet"]) == 2
    assert not [
        d
        for corner in corners
        for d in corner["diagnostics"]
        if d["severity"] != "info"
    ]
    listed = [corner["artifacts"]["values"] for corner in corners]
    assert len(set(listed)) == 4
    for value in listed:
        path = Path(value)
        assert path.read_bytes() == VALUES_BYTES
        assert path.is_relative_to(tmp_path / "artifacts")


def test_a_resumed_run_harvesting_a_terminal_shard_lists_its_values_artifacts(
    tmp_path, monkeypatch
):
    runner, fleet = _shards_with_values(tmp_path, monkeypatch)
    fleet(keep_artifacts=True)
    launches = len(runner.argvs_matching("launch", "--apply"))

    corners, _, environment = fleet(keep_artifacts=True, resume=True)

    assert (
        len(runner.argvs_matching("launch", "--apply")) == launches
    )  # nothing re-billed
    assert [entry["resumed"] for entry in environment["fleet"]] == [True, True]
    for corner in corners:
        assert Path(corner["artifacts"]["values"]).read_bytes() == VALUES_BYTES


def _worker_values_path(corner):
    return f"{REMOTE}/{corner['corner_id']}/{sva.FILENAME}"


def _collected_values_path(corner):
    return f"artifacts/{corner['corner_id']}/{sva.FILENAME}"


def _kept_batch_job(tmp_path, monkeypatch, *, with_file):
    """A one-unit fake job whose report lists a values artifact; with
    ``with_file`` its collected `outputs/` also carries the file."""
    _write_body(tmp_path)
    path = _write_request(
        tmp_path, _batch_request(tmp_path, options={"keep_artifacts": True})
    )
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    document = json.loads(_sim_report())
    corner = document["corners"][0]
    corner["artifacts"]["values"] = _worker_values_path(corner)
    runner.outputs = {"report.json": json.dumps(document)}
    if with_file:
        runner.outputs[_collected_values_path(corner)] = VALUES_BYTES.decode()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    return path


def test_attach_collects_the_values_artifact(tmp_path, monkeypatch):
    path = _kept_batch_job(tmp_path, monkeypatch, with_file=True)
    out = tmp_path / "kept"

    report = sim.run_sim(str(path), attach_job_id="job-1", artifacts_dir=str(out))

    (corner,) = report["corners"]
    assert Path(corner["artifacts"]["values"]).read_bytes() == VALUES_BYTES
    assert Path(corner["artifacts"]["values"]).parent.parent == out
    assert not [d for d in corner["diagnostics"] if d.get("severity") == "error"]


def test_a_job_whose_collection_dropped_the_values_file_lists_none(
    tmp_path, monkeypatch
):
    path = _kept_batch_job(tmp_path, monkeypatch, with_file=False)
    out = tmp_path / "kept"
    stale = out / "tt_1.800_27" / sva.FILENAME
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"previous run")

    report = sim.run_sim(str(path), artifacts_dir=str(out))

    (corner,) = report["corners"]
    assert corner["artifacts"]["values"] is None
    assert stale.read_bytes() == b"previous run"


# ------------------------------------------------------ the `remote` backend


def test_remote_backend_rewrites_the_values_path_like_every_other_artifact(
    tmp_path, monkeypatch
):
    """`remote` pulls the job's whole artifact tree in one copy, so its
    contract for every artifact key is the localized path, existence aside."""
    _write_body(tmp_path)
    artifacts_dir = tmp_path / "artifacts"
    request = _write_request(
        tmp_path, _base_remote_request(options={"keep_artifacts": True})
    )

    def remote_report(state):
        remote_root = remote_transport.artifacts_root(state["remote_job_dir"])
        report = json.loads(_sim_report())
        report["corners"][0]["artifacts"].update(
            log=f"{remote_root}/c/ngspice.log", values=f"{remote_root}/c/{sva.FILENAME}"
        )
        return report

    _install_fake_remote_transport(monkeypatch, remote_report_factory=remote_report)
    report = sim.run_sim(str(request), artifacts_dir=str(artifacts_dir))

    artifacts = report["corners"][0]["artifacts"]
    assert artifacts["values"] == str(artifacts_dir / "c" / sva.FILENAME)
    assert artifacts["log"] == str(artifacts_dir / "c" / "ngspice.log")


# ------------------------------------------------ completion-record recovery


def test_publish_hashes_the_values_artifact_with_the_corners_other_files(tmp_path):
    point = sim.CornerPoint("tt", {}, 0.0)
    directory = tmp_path / "artifacts" / point.slug
    directory.mkdir(parents=True)
    (directory / sva.FILENAME).write_bytes(VALUES_BYTES)
    (directory / "ngspice.log").write_text("log")
    result = _corner(
        point.slug,
        log=str(directory / "ngspice.log"),
        values=str(directory / sva.FILENAME),
    )

    recovery.publish("identity", point, result, "47", str(tmp_path / "artifacts"), 1)

    record = json.loads(
        (tmp_path / "corner-results" / f"{point.slug}.json").read_bytes()
    )
    assert set(record["payload"]["files"]) == {sva.FILENAME, "ngspice.log"}


@SKIP_NO_NGSPICE
def test_an_engine_graded_values_artifact_survives_a_ceiling_kill(
    tmp_path, monkeypatch
):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=(27,))
    fleet.real_engine = True
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))

    (corner,) = report["corners"]
    path = Path(corner["artifacts"]["values"])
    assert path.is_relative_to(tmp_path / "client")
    assert json.loads(path.read_bytes())["values"] == {
        m["name"]: m["value"] for m in corner["measurements"]
    }


def test_a_worker_predating_the_feature_recovers_no_values_key(tmp_path, monkeypatch):
    _, request = setup_job(tmp_path, monkeypatch, temps=(27,))
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "client"))

    (corner,) = report["corners"]
    assert corner["status"] == "pass"
    assert "values" not in corner["artifacts"]

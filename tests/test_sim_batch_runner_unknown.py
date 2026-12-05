"""An ``unknown`` published runner under ``runner_version_check: "enforce"``
warns on stderr before any S3 write (issue #9009).

Split out of ``tests/test_sim_batch.py`` to keep that file under its
file-size ceiling; every helper is imported from there, so the same
no-``aws``/no-S3 fake-transport discipline holds.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_runner_version as runner_version
from klayout_tools.cli import main
from klayout_tools.sim_batch_image import (
    read_batch_runner_images,
    separate_image_profile,
)
from klayout_tools.sim_batch_runner_version import unknown_runner_warning
from test_sim_batch import (
    _PRELAUNCH_CLIENT,
    FAKE_BUCKET,
    _batch_request,
    _config,
    _corner_points,
    _FakeRunner,
    _image,
    _install_fake_batch_transport,
    _pin_client_version,
    _prelaunch_run,
    _provision_script,
    _publish_manifest,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

_UNREADABLE = "the fleet runner's klt version could not be read"
_RULE = "the runner's klt major.minor to equal the client's (0.7)"
_CORNER_IDS = ("tt_1.800_-40", "tt_1.800_27", "tt_1.800_125")
_MATCHING = [_image(klt_version="0.7.0", klt_ref="v0.7.0")]

# Captured at import, before the suite-wide mute (tests/conftest.py) applies.
_WARN_UNKNOWN_RUNNER = runner_version.warn_unknown_runner


@pytest.fixture(autouse=True)
def _unknown_runner_advisory_armed(monkeypatch, _no_host_sim_backend_default):
    """Undo the suite-wide mute: these tests are about the advisory itself."""
    monkeypatch.setattr(runner_version, "warn_unknown_runner", _WARN_UNKNOWN_RUNNER)


def _unknown_warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if _UNREADABLE in line]


def _key_shape(value):
    """The JSON field structure of a report: every key, at every depth."""
    if isinstance(value, dict):
        return {key: _key_shape(item) for key, item in value.items()}
    if isinstance(value, list) and value:
        return [_key_shape(value[0])]
    return type(value).__name__


def _submitting_runner() -> _FakeRunner:
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=_CORNER_IDS)}
    return runner


def _three_corner_request(tmp_path, **overrides) -> dict:
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path, corners={"temperature_c": [-40, 27, 125]}, **overrides
    )
    return request


# --- warns once on unknown + enforce, and the request proceeds ------------- #


def test_unknown_runner_under_enforce_warns_once_and_still_submits(
    tmp_path, monkeypatch, capsys
):
    runner = _prelaunch_run(tmp_path, monkeypatch, [])  # nothing published

    assert len(runner.argvs_matching("launch", "--apply")) == 1
    assert [c["corner_id"] for c in runner.report["corners"]] == list(_CORNER_IDS)
    [line] = _unknown_warnings(capsys.readouterr().err)
    assert line.startswith("klt sim: warning: ")
    assert "published batch image pointer" in line
    assert f"this client (klt {_PRELAUNCH_CLIENT})" in line
    assert _RULE in line
    assert "refuses the job with exit 87 after the instance launches" in line
    assert (
        "submit from a client of the runner's major.minor, or update the "
        "runner image" in line
    )
    # The runner's version is unknown, so none is stated as the runner's.
    assert "runs klt" not in line


def test_unknown_runner_warning_precedes_the_first_s3_write(
    tmp_path, monkeypatch, capsys
):
    seen: list[str] = []
    _pin_client_version(monkeypatch, _PRELAUNCH_CLIENT)
    _publish_manifest(tmp_path, monkeypatch, [])
    runner = _submitting_runner()

    def _record(argv, timeout_s):
        if "s3" in " ".join(argv) and not seen:
            seen.append(capsys.readouterr().err)
        return runner(argv, timeout_s)

    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sb, "_run_subprocess", _record)
    request = _three_corner_request(tmp_path)
    sim.run_sim(str(_write_request(tmp_path, request)))

    assert seen, "the fake transport wrote nothing to S3"
    [line] = _unknown_warnings(seen[0])
    assert line.startswith("klt sim: warning: ")


def test_unknown_runner_dry_run_warns_once_and_stays_valid(
    tmp_path, monkeypatch, capsys
):
    _pin_client_version(monkeypatch, _PRELAUNCH_CLIENT)
    _publish_manifest(tmp_path, monkeypatch, [])
    request = _three_corner_request(tmp_path)
    path = _write_request(tmp_path, request)

    assert main(["sim", str(path), "--dry-run", "--format", "json"]) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "valid"
    assert report["published_runner"] == {
        "status": "unknown",
        "client_klt_version": _PRELAUNCH_CLIENT,
        "images": [],
    }
    [line] = _unknown_warnings(captured.err)
    assert line.startswith("klt sim: warning: ")
    assert _RULE in line
    # stdout is the report alone; the warning never enters the JSON.
    assert _UNREADABLE not in captured.out


def _submit_cli(tmp_path, monkeypatch, capsys, images) -> tuple[int, dict, str]:
    """`klt sim --format json` through the CLI on the fake transport: the
    exit code, the parsed stdout report and stderr."""
    _pin_client_version(monkeypatch, _PRELAUNCH_CLIENT)
    _publish_manifest(tmp_path, monkeypatch, images)
    runner = _submitting_runner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    request = _three_corner_request(tmp_path)
    code = main(["sim", str(_write_request(tmp_path, request)), "--format", "json"])
    captured = capsys.readouterr()
    assert len(runner.argvs_matching("launch", "--apply")) == 1
    return code, json.loads(captured.out), captured.err


def test_unknown_runner_json_submit_keeps_stdout_one_report(
    tmp_path, monkeypatch, capsys
):
    code, report, err = _submit_cli(tmp_path, monkeypatch, capsys, [])

    [line] = _unknown_warnings(err)
    assert line.startswith("klt sim: warning: ")
    assert _UNREADABLE not in json.dumps(report)
    # No new exit code: a known matching runner gives the run's own outcome.
    known = _submit_cli(tmp_path, monkeypatch, capsys, _MATCHING)
    assert code == known[0]
    assert _unknown_warnings(known[2]) == []


def test_unknown_runner_adds_no_json_field_to_the_submitted_report(
    tmp_path, monkeypatch, capsys
):
    unknown = _prelaunch_run(tmp_path, monkeypatch, []).report
    capsys.readouterr()
    known = _prelaunch_run(tmp_path, monkeypatch, _MATCHING).report

    assert _key_shape(unknown) == _key_shape(known)
    assert _UNREADABLE not in json.dumps(unknown)


def test_sharded_request_warns_once_not_once_per_shard(tmp_path, monkeypatch, capsys):
    _pin_client_version(monkeypatch, _PRELAUNCH_CLIENT)
    _publish_manifest(tmp_path, monkeypatch, [])
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    def _register_shard_report(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(
                    corner_ids=tuple(
                        f"tt_1.800_{int(point['temperature_c'])}"
                        for point in document["_explicit_points"]
                    )
                )
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _register_shard_report)
    corners, _, environment = sb._run_batch_fleet(
        corner_points=_corner_points(3),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        request={
            "netlist": "body.spice",
            "batch": {
                "bucket": FAKE_BUCKET,
                "provision_script_path": str(_provision_script(tmp_path)),
                "poll_interval_s": 0.0,
            },
        },
        hosts=2,
        measurements_spec=[],
    )

    assert len(environment["fleet"]) == 2
    assert [corner["corner_id"] for corner in corners] == [
        "tt_1.800_0",
        "tt_1.800_1",
        "tt_1.800_2",
    ]
    assert len(_unknown_warnings(capsys.readouterr().err)) == 1


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_unknown_runner_advisory_yields_to_a_refusal_envelope(
    tmp_path, monkeypatch, capsys, fmt
):
    """A later refusal keeps its contract: under ``--format json`` stderr is
    the one error envelope (the advisory is dropped with it, #6935); in text
    mode the advisory stays, ahead of the refusal."""
    _pin_client_version(monkeypatch, _PRELAUNCH_CLIENT)
    _publish_manifest(tmp_path, monkeypatch, [])
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request = _three_corner_request(tmp_path, options={"timeout_s": 400})
    request["batch"].update(max_job_seconds=360, job_ceiling_check="enforce")
    path = _write_request(tmp_path, request)

    assert main(["sim", str(path), "--dry-run", "--format", fmt]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    if fmt == "json":
        envelope = json.loads(captured.err)
        assert envelope["error"]["code"] == sb.BATCH_JOB_CEILING_CODE
    else:
        assert len(_unknown_warnings(captured.err)) == 1
        assert "exceeds" in captured.err


# --- silent wherever the rule does not apply ------------------------------- #


def test_prelaunch_mismatch_under_enforce_refuses_without_the_unknown_warning(
    tmp_path, monkeypatch, capsys
):
    with pytest.raises(sim.SimError) as excinfo:
        _prelaunch_run(tmp_path, monkeypatch, [_image(klt_version="0.6.0")])

    assert excinfo.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    assert _unknown_warnings(capsys.readouterr().err) == []


@pytest.mark.parametrize(
    ("images", "batch_overrides"),
    [
        (_MATCHING, {}),
        ([], {"runner_version_check": "warn"}),
        ([_image(klt_version="0.6.0")], {"runner_version_check": "warn"}),
    ],
    ids=["match", "unknown-under-warn", "mismatch-under-warn"],
)
def test_no_unknown_runner_warning_for_match_or_under_warn(
    tmp_path, monkeypatch, capsys, images, batch_overrides
):
    runner = _prelaunch_run(tmp_path, monkeypatch, images, **batch_overrides)

    assert len(runner.argvs_matching("launch", "--apply")) == 1
    assert _unknown_warnings(capsys.readouterr().err) == []


def test_separate_image_profile_pdk_is_unknown_by_design_and_silent(
    tmp_path, monkeypatch, capsys
):
    # The real reader: it serves no S3 read at all for this PDK.
    monkeypatch.setattr(
        sb.sim_batch_image, "read_batch_runner_images", read_batch_runner_images
    )
    _pin_client_version(monkeypatch, _PRELAUNCH_CLIENT)
    runner = _submitting_runner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path, models={"pdk": "ihp-sg13cmos5l"})
    path = _write_request(tmp_path, request)

    report = sim.run_sim(path)

    assert (
        sb._assess_published_runner(request, _config(tmp_path))["status"] == "unknown"
    )
    assert [c["corner_id"] for c in report["corners"]] == list(_CORNER_IDS)
    assert len(runner.argvs_matching("launch", "--apply")) == 1
    assert _unknown_warnings(capsys.readouterr().err) == []


@pytest.mark.parametrize(
    ("pdk", "separate"),
    [
        ("ihp-sg13cmos5l", True),
        ("ihp-sg13cmos5l-cr-30", True),
        ("sg13cmos5l", False),
        ("ihp-sg13g2", False),
        ("sky130A", False),
        ("", False),
        (None, False),
    ],
)
def test_separate_image_profile_is_the_pointer_readers_own_rule(pdk, separate):
    assert separate_image_profile(pdk) is separate


# --- the message ------------------------------------------------------------ #


@pytest.mark.parametrize(
    "client", ["0.7.0", "0.7.3", _PRELAUNCH_CLIENT, "0.7.0.dev0+unknown"]
)
def test_warning_states_the_rule_with_the_clients_major_minor(client):
    line = unknown_runner_warning(client)

    assert line is not None and line.startswith("klt sim: warning: ")
    assert _UNREADABLE in line
    assert f"this client (klt {client})" in line
    assert "the client's (0.7)" in line
    assert "exit 87" in line


@pytest.mark.parametrize("client", ["7", "0", "not-a-version", "", "v0.7.1"])
def test_no_warning_for_a_client_without_a_major_minor(client):
    # Such a client cannot be pinned at all; the job command refuses it.
    assert unknown_runner_warning(client) is None


def test_no_warning_when_the_client_itself_has_no_major_minor(
    tmp_path, monkeypatch, capsys
):
    _pin_client_version(monkeypatch, "7")
    _publish_manifest(tmp_path, monkeypatch, [])

    sb.resolve_batch_config(_batch_request(tmp_path), corner_count=3, timeout_s=30.0)

    assert capsys.readouterr().err == ""
